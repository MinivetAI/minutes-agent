#define _GNU_SOURCE
#include "alfred_c.h"
#include "json_schema.h"
#include "logging.h"

#include <curl/curl.h>
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef struct {
    char *data;
    size_t len;
} MemBuf;

static size_t write_cb(char *ptr, size_t size, size_t nmemb, void *userdata) {
    size_t n = size * nmemb;
    MemBuf *buf = userdata;
    char *next = realloc(buf->data, buf->len + n + 1);
    if (!next) return 0;
    buf->data = next;
    memcpy(buf->data + buf->len, ptr, n);
    buf->len += n;
    buf->data[buf->len] = '\0';
    return n;
}

static char *dup_or_empty(const char *s) {
    char *out = strdup(s ? s : "");
    return out;
}

static char *dup_strip_trailing_slash(const char *s) {
    char *out = dup_or_empty(s);
    size_t len = strlen(out);
    while (len > 0 && out[len - 1] == '/') out[--len] = '\0';
    return out;
}

int alfred_server_init(AlfredServer *server, const char *base_url, const char *model,
                       const char *api_key, int max_concurrent, double timeout_seconds,
                       int max_tokens, int retries, double backoff_seconds, int disable_thinking,
                       int allow_unguided_repair, const char *extra_payload_json, char **error) {
    memset(server, 0, sizeof(*server));
    server->base_url = dup_strip_trailing_slash(base_url);
    server->model = dup_or_empty(model);
    server->api_key = api_key && *api_key ? strdup(api_key) : NULL;
    server->max_tokens = max_tokens > 0 ? max_tokens : 1024;
    server->max_concurrent = max_concurrent > 0 ? max_concurrent : 64;
    server->timeout_seconds = timeout_seconds > 0 ? timeout_seconds : 300;
    server->retries = retries >= 0 ? retries : 3;
    server->backoff_seconds = backoff_seconds >= 0 ? backoff_seconds : 0.5;
    server->allow_unguided_repair = allow_unguided_repair;
    server->extra_payload = json_object();
    if (extra_payload_json && *extra_payload_json) {
        json_error_t jerr;
        json_t *extra = json_loads(extra_payload_json, 0, &jerr);
        if (!json_is_object(extra)) {
            if (error) asprintf(error, "MINUTES_AGENT_LLM_EXTRA_PAYLOAD_JSON must be a JSON object: %s", jerr.text);
            json_decref(extra);
            free(server->base_url);
            free(server->model);
            free(server->api_key);
            json_decref(server->extra_payload);
            memset(server, 0, sizeof(*server));
            return -1;
        }
        json_object_update(server->extra_payload, extra);
        json_decref(extra);
    }
    if (disable_thinking && !json_object_get(server->extra_payload, "chat_template_kwargs")) {
        json_t *kwargs = json_object();
        json_object_set_new(kwargs, "enable_thinking", json_false());
        json_object_set_new(server->extra_payload, "chat_template_kwargs", kwargs);
    }
    if (pthread_mutex_init(&server->limiter_mu, NULL) != 0 ||
        pthread_cond_init(&server->limiter_cv, NULL) != 0) {
        json_decref(server->extra_payload);
        return -1;
    }
    curl_global_init(CURL_GLOBAL_DEFAULT);
    return 0;
}

void alfred_server_destroy(AlfredServer *server) {
    if (!server) return;
    free(server->base_url);
    free(server->model);
    free(server->api_key);
    json_decref(server->extra_payload);
    pthread_mutex_destroy(&server->limiter_mu);
    pthread_cond_destroy(&server->limiter_cv);
    curl_global_cleanup();
}

static void limiter_acquire(AlfredServer *server) {
    pthread_mutex_lock(&server->limiter_mu);
    while (server->limiter_in_use >= server->max_concurrent) {
        pthread_cond_wait(&server->limiter_cv, &server->limiter_mu);
    }
    server->limiter_in_use++;
    pthread_mutex_unlock(&server->limiter_mu);
}

static void limiter_release(AlfredServer *server) {
    pthread_mutex_lock(&server->limiter_mu);
    if (server->limiter_in_use > 0) server->limiter_in_use--;
    pthread_cond_signal(&server->limiter_cv);
    pthread_mutex_unlock(&server->limiter_mu);
}

static int retryable_status(long status) {
    return status == 408 || status == 409 || status == 429 || status == 500 ||
           status == 502 || status == 503 || status == 504;
}

static double monotonic_seconds(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1000000000.0;
}

static void append_part(char **out, const char *part) {
    char *next = NULL;
    asprintf(&next, "%s%s", *out ? *out : "", part ? part : "");
    free(*out);
    *out = next;
}

static char *py_quote_string(const char *s) {
    char *out = strdup("'");
    for (const unsigned char *p = (const unsigned char *)(s ? s : ""); *p; p++) {
        char buf[8];
        switch (*p) {
            case '\\': append_part(&out, "\\\\"); break;
            case '\'': append_part(&out, "\\'"); break;
            case '\n': append_part(&out, "\\n"); break;
            case '\r': append_part(&out, "\\r"); break;
            case '\t': append_part(&out, "\\t"); break;
            default:
                if (*p < 32) {
                    snprintf(buf, sizeof(buf), "\\x%02x", *p);
                    append_part(&out, buf);
                } else {
                    buf[0] = (char)*p;
                    buf[1] = '\0';
                    append_part(&out, buf);
                }
        }
    }
    append_part(&out, "'");
    return out;
}

static char *py_repr_value(json_t *value, int raw_string) {
    if (json_is_string(value)) {
        return raw_string ? strdup(json_string_value(value)) : py_quote_string(json_string_value(value));
    }
    if (json_is_null(value)) return strdup("None");
    if (json_is_true(value)) return strdup("True");
    if (json_is_false(value)) return strdup("False");
    if (json_is_integer(value) || json_is_real(value)) {
        char *dump = json_dumps(value, JSON_COMPACT | JSON_ENCODE_ANY);
        return dump ? dump : strdup("None");
    }
    if (json_is_array(value)) {
        char *out = strdup("[");
        size_t i;
        json_t *child;
        json_array_foreach(value, i, child) {
            if (i) append_part(&out, ", ");
            char *child_repr = py_repr_value(child, 0);
            append_part(&out, child_repr);
            free(child_repr);
        }
        append_part(&out, "]");
        return out;
    }
    if (json_is_object(value)) {
        char *out = strdup("{");
        const char *key;
        json_t *child;
        int first = 1;
        json_object_foreach(value, key, child) {
            if (!first) append_part(&out, ", ");
            first = 0;
            char *key_repr = py_quote_string(key);
            char *child_repr = py_repr_value(child, 0);
            append_part(&out, key_repr);
            append_part(&out, ": ");
            append_part(&out, child_repr);
            free(key_repr);
            free(child_repr);
        }
        append_part(&out, "}");
        return out;
    }
    return strdup("");
}

static json_t *build_payload_with_extra(AlfredServer *server, json_t *messages, const char *output_model,
                                        const char *output_schema_json, int max_tokens, int guided,
                                        const char *task_extra_payload_json, char **error) {
    json_error_t jerr;
    json_t *payload = json_object();
    json_object_set_new(payload, "model", json_string(server->model));
    json_object_set(payload, "messages", messages);
    json_object_set_new(payload, "temperature", json_real(0.0));
    json_object_set_new(payload, "max_tokens", json_integer(max_tokens > 0 ? max_tokens : server->max_tokens));

    if (json_is_object(server->extra_payload)) json_object_update(payload, server->extra_payload);
    if (task_extra_payload_json && *task_extra_payload_json) {
        json_t *task_extra = json_loads(task_extra_payload_json, 0, &jerr);
        if (!json_is_object(task_extra)) {
            if (error) asprintf(error, "task request_extra_json must be an object: %s", jerr.text);
            json_decref(task_extra);
            json_decref(payload);
            return NULL;
        }
        json_object_update(payload, task_extra);
        json_decref(task_extra);
    }

    if (!guided) return payload;

    json_t *schema = json_loads(output_schema_json, 0, &jerr);
    if (!schema) {
        if (error) asprintf(error, "failed to parse output schema: %s", jerr.text);
        json_decref(payload);
        return NULL;
    }
    json_t *json_schema = json_object();
    json_object_set_new(json_schema, "name", json_string(output_model));
    json_object_set_new(json_schema, "schema", schema);
    json_t *response_format = json_object();
    json_object_set_new(response_format, "type", json_string("json_schema"));
    json_object_set_new(response_format, "json_schema", json_schema);
    json_object_set_new(payload, "response_format", response_format);
    return payload;
}

json_t *alfred_build_payload(AlfredServer *server, json_t *messages, const char *output_model,
                             const char *output_schema_json, int max_tokens, int guided, char **error) {
    return build_payload_with_extra(server, messages, output_model, output_schema_json,
                                    max_tokens, guided, NULL, error);
}

static char *post_chat(AlfredServer *server, json_t *payload, const char *output_model,
                       int repair_attempt, int retry_attempt, double timeout_seconds,
                       long *status, char **error) {
    char *body = json_dumps(payload, JSON_COMPACT);
    if (!body) {
        if (error) *error = strdup("failed to serialize LLM payload");
        return NULL;
    }

    size_t url_len = strlen(server->base_url) + strlen("/chat/completions") + 2;
    char *url = malloc(url_len);
    snprintf(url, url_len, "%s/chat/completions", server->base_url);

    CURL *curl = curl_easy_init();
    if (!curl) {
        free(body);
        free(url);
        if (error) *error = strdup("curl_easy_init failed");
        return NULL;
    }

    struct curl_slist *headers = NULL;
    headers = curl_slist_append(headers, "Content-Type: application/json");
    if (server->api_key) {
        char *auth = NULL;
        asprintf(&auth, "Authorization: Bearer %s", server->api_key);
        headers = curl_slist_append(headers, auth);
        free(auth);
    }

    MemBuf response = {0};
    curl_easy_setopt(curl, CURLOPT_URL, url);
    curl_easy_setopt(curl, CURLOPT_POST, 1L);
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDS, body);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, write_cb);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &response);
    long timeout_ms = (long)((timeout_seconds > 0 ? timeout_seconds : server->timeout_seconds) * 1000.0);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT_MS, timeout_ms);

    LOG_INFO("event=llm_call_start url=%s configured_model=%s output_model=%s repair_attempt=%d retry_attempt=%d timeout_ms=%ld request_bytes=%zu",
             url, server->model, output_model, repair_attempt, retry_attempt, timeout_ms, strlen(body));
    double call_started = monotonic_seconds();
    limiter_acquire(server);
    CURLcode rc = curl_easy_perform(curl);
    limiter_release(server);
    double duration_ms = (monotonic_seconds() - call_started) * 1000.0;
    curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, status);

    if (rc != CURLE_OK) {
        LOG_ERROR("event=llm_transport_error url=%s configured_model=%s output_model=%s repair_attempt=%d retry_attempt=%d curl_code=%d duration_ms=%.2f error=\"%s\"",
                  url, server->model, output_model, repair_attempt, retry_attempt,
                  (int)rc, duration_ms, curl_easy_strerror(rc));
        if (error) asprintf(error, "LLM request failed: %s", curl_easy_strerror(rc));
        free(response.data);
        response.data = NULL;
    } else if (*status >= 400) {
        LOG_ERROR("event=llm_http_error url=%s configured_model=%s output_model=%s repair_attempt=%d retry_attempt=%d status=%ld duration_ms=%.2f response_bytes=%zu",
                  url, server->model, output_model, repair_attempt, retry_attempt,
                  *status, duration_ms, response.len);
    } else {
        LOG_INFO("event=llm_call_complete url=%s configured_model=%s output_model=%s repair_attempt=%d retry_attempt=%d status=%ld duration_ms=%.2f response_bytes=%zu",
                 url, server->model, output_model, repair_attempt, retry_attempt,
                 *status, duration_ms, response.len);
    }

    curl_slist_free_all(headers);
    curl_easy_cleanup(curl);
    free(body);
    free(url);
    return response.data;
}

static json_t *message(const char *role, const char *content) {
    json_t *m = json_object();
    json_object_set_new(m, "role", json_string(role));
    json_object_set_new(m, "content", json_string(content ? content : ""));
    return m;
}

static json_t *ordered_object_copy(json_t *source, const char *const *keys, size_t key_count) {
    json_t *ordered = json_object();
    for (size_t i = 0; i < key_count; i++) {
        json_t *value = json_object_get(source, keys[i]);
        if (value) json_object_set(ordered, keys[i], value);
    }
    const char *key;
    json_t *value;
    json_object_foreach(source, key, value) {
        if (!json_object_get(ordered, key)) json_object_set(ordered, key, value);
    }
    return ordered;
}

static void order_feed_profile_schema(json_t *schema) {
    static const char *const profile_fields[] = {
        "summary_text", "mission_queries", "product_queries", "daypart_profiles"
    };
    static const char *const daypart_fields[] = {
        "daypart", "day_type", "summary_text", "mission_queries", "product_queries"
    };
    json_t *properties = json_object_get(schema, "properties");
    if (json_is_object(properties)) {
        json_object_set_new(schema, "properties",
                            ordered_object_copy(properties, profile_fields,
                                                sizeof(profile_fields) / sizeof(profile_fields[0])));
    }
    json_t *defs = json_object_get(schema, "$defs");
    json_t *daypart = json_is_object(defs) ? json_object_get(defs, "FeedDaypartQueryProfile") : NULL;
    properties = json_is_object(daypart) ? json_object_get(daypart, "properties") : NULL;
    if (json_is_object(properties)) {
        json_object_set_new(daypart, "properties",
                            ordered_object_copy(properties, daypart_fields,
                                                sizeof(daypart_fields) / sizeof(daypart_fields[0])));
    }
}

static char *input_to_content(json_t *input) {
    if (!json_is_object(input)) {
        return py_repr_value(input, 1);
    }
    char *out = strdup("");
    const char *key;
    json_t *val;
    json_object_foreach(input, key, val) {
        char *dump = py_repr_value(val, 1);
        char *next = NULL;
        asprintf(&next, "%s**%s**\n%s\n\n", out, key, dump ? dump : "None");
        free(out);
        free(dump);
        out = next;
    }
    return out;
}

static json_t *extract_message_content(const char *body, char **assistant_content,
                                      int *hit_output_limit, char **error) {
    json_error_t jerr;
    json_t *root = json_loads(body, 0, &jerr);
    if (!root) {
        if (error) asprintf(error, "LLM HTTP body is not JSON: %s", jerr.text);
        return NULL;
    }
    json_t *choices = json_object_get(root, "choices");
    json_t *first = json_is_array(choices) ? json_array_get(choices, 0) : NULL;
    json_t *msg = first ? json_object_get(first, "message") : NULL;
    json_t *content = msg ? json_object_get(msg, "content") : NULL;
    if (!json_is_string(content)) {
        if (error) *error = strdup("LLM response missing choices[0].message.content");
        json_decref(root);
        return NULL;
    }
    if (assistant_content) *assistant_content = strdup(json_string_value(content));
    const char *content_text = json_string_value(content);
    const char *finish = first ? json_string_value(json_object_get(first, "finish_reason")) : NULL;
    if (hit_output_limit) *hit_output_limit = finish && strcmp(finish, "length") == 0;
    json_t *parsed = json_loads(content_text, 0, &jerr);
    if (!parsed && error) asprintf(error, "LLM content is not JSON: %s", jerr.text);
    json_decref(root);
    return parsed;
}

json_t *alfred_task_do_with_extra_and_timeout(AlfredServer *server, const char *instruction,
                                              const char *output_model, const char *output_schema_json,
                                              json_t *input, int max_tokens, int repair_attempts,
                                              double timeout_seconds, const char *task_extra_payload_json,
                                              char **error) {
    json_error_t jerr;
    json_t *schema = json_loads(output_schema_json, 0, &jerr);
    if (!schema) {
        if (error) asprintf(error, "failed to parse output schema: %s", jerr.text);
        return NULL;
    }
    if (strcmp(output_model, "FeedProfileOutput") == 0) order_feed_profile_schema(schema);

    char *content = input_to_content(input);
    json_t *messages = json_array();
    json_array_append_new(messages, message("system", instruction));
    json_array_append_new(messages, message("user", content));
    free(content);

    int attempts = repair_attempts >= 0 ? repair_attempts : 1;
    int feed_profile = strcmp(output_model, "FeedProfileOutput") == 0;
    int force_unguided_repair = 0;
    double started = monotonic_seconds();
    for (int attempt = 0; attempt <= attempts; attempt++) {
        if (timeout_seconds > 0 && monotonic_seconds() - started >= timeout_seconds) {
            LOG_WARN("event=llm_task_timeout output_model=%s elapsed_seconds=%.3f timeout_seconds=%.3f",
                     output_model, monotonic_seconds() - started, timeout_seconds);
            if (error) *error = strdup("LLM task timed out");
            json_decref(messages);
            json_decref(schema);
            return NULL;
        }
        char *payload_error = NULL;
        int guided = !(attempt > 0 &&
                       (force_unguided_repair || server->allow_unguided_repair));
        json_t *payload = build_payload_with_extra(server, messages, output_model, output_schema_json,
                                                   max_tokens, guided, task_extra_payload_json,
                                                   &payload_error);
        if (!payload) {
            if (error) *error = payload_error ? payload_error : strdup("failed to build LLM payload");
            json_decref(messages);
            json_decref(schema);
            return NULL;
        }

        char *body = NULL;
        long status = 0;
        char *http_error = NULL;
        for (int r = 0; r <= server->retries; r++) {
            double call_timeout = 0;
            if (timeout_seconds > 0) {
                call_timeout = timeout_seconds - (monotonic_seconds() - started);
                if (call_timeout <= 0) {
                    LOG_WARN("event=llm_task_timeout output_model=%s elapsed_seconds=%.3f timeout_seconds=%.3f",
                             output_model, monotonic_seconds() - started, timeout_seconds);
                    if (error) *error = strdup("LLM task timed out");
                    free(http_error);
                    json_decref(payload);
                    json_decref(messages);
                    json_decref(schema);
                    return NULL;
                }
            }
            free(http_error);
            http_error = NULL;
            body = post_chat(server, payload, output_model, attempt + 1, r + 1,
                             call_timeout, &status, &http_error);
            if (body && status < 400) break;
            if (r < server->retries && (http_error || retryable_status(status))) {
                double wait = server->backoff_seconds * pow(2.0, r);
                if (timeout_seconds > 0) {
                    double remaining = timeout_seconds - (monotonic_seconds() - started);
                    if (remaining <= 0) break;
                    if (wait > remaining) wait = remaining;
                }
                LOG_WARN("event=llm_retry output_model=%s attempt=%d max_retries=%d status=%ld wait_seconds=%.3f transport_error=%d",
                         output_model, r + 1, server->retries, status, wait, http_error ? 1 : 0);
                usleep((useconds_t)(wait * 1000000.0));
                free(body);
                body = NULL;
                continue;
            }
            break;
        }
        json_decref(payload);
        if (!body || status >= 400) {
            if (error) {
                if (body) asprintf(error, "LLM request failed [%ld]: %s", status, body);
                else *error = http_error ? strdup(http_error) : strdup("LLM request failed");
            }
            free(http_error);
            free(body);
            json_decref(messages);
            json_decref(schema);
            return NULL;
        }
        free(http_error);

        char *parse_error = NULL;
        char *assistant_content = NULL;
        int hit_output_limit = 0;
        json_t *parsed = extract_message_content(body, &assistant_content,
                                                 &hit_output_limit, &parse_error);
        int retry_truncated_profile = feed_profile && hit_output_limit;
        if (retry_truncated_profile) force_unguided_repair = 1;
        if (parsed) {
            char verr[512];
            schema_apply_defaults(schema, schema, parsed);
            schema_prune_extra(schema, schema, parsed);
            if (schema_validate(schema, schema, parsed, verr, sizeof(verr)) == 0) {
                free(body);
                free(assistant_content);
                json_decref(messages);
                json_decref(schema);
                return parsed;
            }
            free(parse_error);
            parse_error = strdup(verr);
            json_decref(parsed);
        }

        if (attempt >= attempts) {
            LOG_ERROR("event=llm_output_invalid output_model=%s attempts=%d error=\"%s\"",
                      output_model, attempts + 1, parse_error ? parse_error : "LLM output failed validation");
            if (error) *error = parse_error ? parse_error : strdup("LLM output failed validation");
            free(body);
            free(assistant_content);
            json_decref(messages);
            json_decref(schema);
            return NULL;
        }
        char *repair = NULL;
        if (retry_truncated_profile) {
            asprintf(&repair,
                     "The previous completion hit its output limit. Return a concise, complete JSON object with this shape: {\"summary_text\":\"...\",\"mission_queries\":[\"...\"],\"product_queries\":[\"...\"],\"daypart_profiles\":[]}. Each daypart profile, when supported, must contain daypart, day_type, summary_text, mission_queries, and product_queries. Use empty daypart_profiles when no daypart is supported. Do not repeat placeholders or unfinished text.");
        } else {
            json_array_append_new(messages, message("assistant", assistant_content ? assistant_content : body));
            asprintf(&repair,
                     "That response was invalid: %s. Reply with only JSON matching the required schema.",
                     parse_error ? parse_error : "invalid JSON");
        }
        int next_guided = !(server->allow_unguided_repair && (attempt + 1) > 0);
        LOG_WARN("event=llm_repair_attempt output_model=%s attempt=%d max_attempts=%d next_guided=%d error=\"%s\"",
                 output_model, attempt + 1, attempts + 1, next_guided,
                 parse_error ? parse_error : "invalid JSON");
        json_array_append_new(messages, message("user", repair));
        free(repair);
        free(assistant_content);
        free(parse_error);
        free(body);
    }

    json_decref(messages);
    json_decref(schema);
    if (error) *error = strdup("unreachable LLM task failure");
    return NULL;
}

json_t *alfred_task_do_with_timeout(AlfredServer *server, const char *instruction,
                                    const char *output_model, const char *output_schema_json,
                                    json_t *input, int max_tokens, int repair_attempts,
                                    double timeout_seconds, char **error) {
    return alfred_task_do_with_extra_and_timeout(server, instruction, output_model,
                                                 output_schema_json, input, max_tokens,
                                                 repair_attempts, timeout_seconds, NULL, error);
}

json_t *alfred_task_do(AlfredServer *server, const char *instruction, const char *output_model,
                       const char *output_schema_json, json_t *input, int max_tokens,
                       int repair_attempts, char **error) {
    return alfred_task_do_with_timeout(server, instruction, output_model, output_schema_json,
                                       input, max_tokens, repair_attempts, 0, error);
}
