#define _GNU_SOURCE
#include "alfred_c.h"
#include "json_schema.h"
#include "logging.h"
#include "minutes_logic.h"

#include <arpa/inet.h>
#include <ctype.h>
#include <jansson.h>
#include <microhttpd.h>
#include <netinet/in.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define DEFAULT_TASKS "dimension_summary,purchase_behavior_summary"
#define DEFAULT_VLLM_URL "http://localhost:8000/v1"
#define DEFAULT_MODEL "Qwen35"
#define DEFAULT_PROVIDER "qwen"
#define DEFAULT_PERPLEXITY_URL "https://api.perplexity.ai"
#define DEFAULT_HOST "0.0.0.0"
#define DEFAULT_PORT 8067
#define DEFAULT_MAX_CONCURRENT 64
#define DEFAULT_MAX_REQUEST_BYTES 1048576
#define DEFAULT_LLM_TIMEOUT_SECONDS 300.0
#define DEFAULT_LLM_MAX_TOKENS 1024
#define DEFAULT_LLM_RETRIES 3
#define DEFAULT_LLM_BACKOFF_SECONDS 0.5

typedef struct {
    AppConfig cfg;
    AlfredServer server;
} AppState;

typedef struct {
    char *body;
    char *method;
    char *url;
    double started_at;
    size_t len;
    int status;
    int too_large;
} RequestBody;

static volatile sig_atomic_t keep_running = 1;

static void on_signal(int sig) {
    (void)sig;
    keep_running = 0;
}

static double now_seconds(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1000000000.0;
}

static int parse_bool_value(const char *value, int fallback) {
    if (!value || !*value) return fallback;
    char b[16];
    snprintf(b, sizeof(b), "%s", value);
    for (char *p = b; *p; p++) *p = (char)tolower((unsigned char)*p);
    return strcmp(b, "1") == 0 || strcmp(b, "true") == 0 || strcmp(b, "yes") == 0 ||
           strcmp(b, "y") == 0 || strcmp(b, "on") == 0;
}

static void config_init(AppConfig *cfg) {
    load_dotenv_file(".env");
    cfg->tasks = xstrdup(env_default("MINUTES_AGENT_TASKS", DEFAULT_TASKS));
    cfg->provider = xstrdup(env_default("MINUTES_AGENT_PROVIDER", DEFAULT_PROVIDER));
    cfg->vllm_url = xstrdup(env_default("MINUTES_AGENT_VLLM_URL", DEFAULT_VLLM_URL));
    cfg->perplexity_url = xstrdup(env_default("MINUTES_AGENT_PERPLEXITY_URL", DEFAULT_PERPLEXITY_URL));
    cfg->model = xstrdup(env_default("MINUTES_AGENT_MODEL", DEFAULT_MODEL));
    cfg->host = xstrdup(env_default("MINUTES_AGENT_HOST", DEFAULT_HOST));
    cfg->port = env_int_default("MINUTES_AGENT_PORT", DEFAULT_PORT);
    cfg->max_concurrent = env_int_default("MINUTES_AGENT_MAX_CONCURRENT", DEFAULT_MAX_CONCURRENT);
    cfg->max_request_bytes = (size_t)env_int_default("MINUTES_AGENT_MAX_REQUEST_BYTES", DEFAULT_MAX_REQUEST_BYTES);
    cfg->llm_timeout_seconds = env_double_default("MINUTES_AGENT_LLM_TIMEOUT_SECONDS", DEFAULT_LLM_TIMEOUT_SECONDS);
    cfg->llm_max_tokens = env_int_default("MINUTES_AGENT_LLM_MAX_TOKENS", DEFAULT_LLM_MAX_TOKENS);
    cfg->llm_retries = env_int_default("MINUTES_AGENT_LLM_RETRIES", DEFAULT_LLM_RETRIES);
    cfg->llm_backoff_seconds = env_double_default("MINUTES_AGENT_LLM_BACKOFF_SECONDS", DEFAULT_LLM_BACKOFF_SECONDS);
    cfg->disable_thinking_configured = getenv("MINUTES_AGENT_DISABLE_THINKING") != NULL;
    cfg->disable_thinking = env_bool_default("MINUTES_AGENT_DISABLE_THINKING", 0);
    cfg->allow_unguided_repair = env_bool_default("MINUTES_AGENT_ALLOW_UNGUIDED_REPAIR", 0);
    cfg->llm_extra_payload_json = xstrdup(env_default("MINUTES_AGENT_LLM_EXTRA_PAYLOAD_JSON", ""));
    cfg->list_tasks = env_bool_default("MINUTES_AGENT_LIST_TASKS", 0);
    cfg->reload = env_bool_default("MINUTES_AGENT_RELOAD", 0);
    cfg->indian_context_file = xstrdup(env_default("MINUTES_AGENT_INDIAN_CONTEXT_FILE", "resources/indian_context.json"));
    cfg->brand_context_file = xstrdup(env_default("MINUTES_AGENT_BRAND_CONTEXT_FILE", "resources/brand_context.json"));
    cfg->category_jumps_file = xstrdup(env_default("MINUTES_AGENT_CATEGORY_JUMPS_FILE", "resources/category_jumps.v1.json"));
    cfg->dimension_reference_file = xstrdup(env_default("MINUTES_AGENT_DIMENSION_REFERENCE_FILE", "resources/dimension-reference.json"));
}

static void config_destroy(AppConfig *cfg) {
    free(cfg->tasks);
    free(cfg->provider);
    free(cfg->vllm_url);
    free(cfg->perplexity_url);
    free(cfg->model);
    free(cfg->host);
    free(cfg->indian_context_file);
    free(cfg->brand_context_file);
    free(cfg->category_jumps_file);
    free(cfg->dimension_reference_file);
    free(cfg->llm_extra_payload_json);
}

static void parse_args(AppConfig *cfg, int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        const char *v = i + 1 < argc ? argv[i + 1] : NULL;
        if (strcmp(a, "--list-tasks") == 0) cfg->list_tasks = 1;
        else if (strcmp(a, "--reload") == 0) cfg->reload = 1;
        else if (v && strcmp(a, "--tasks") == 0) { free(cfg->tasks); cfg->tasks = xstrdup(v); i++; }
        else if (v && strcmp(a, "--vllm-url") == 0) { free(cfg->vllm_url); cfg->vllm_url = xstrdup(v); i++; }
        else if (v && strcmp(a, "--perplexity-url") == 0) { free(cfg->perplexity_url); cfg->perplexity_url = xstrdup(v); i++; }
        else if (v && strcmp(a, "--model") == 0) { free(cfg->model); cfg->model = xstrdup(v); i++; }
        else if (v && strcmp(a, "--provider") == 0) { free(cfg->provider); cfg->provider = xstrdup(v); i++; }
        else if (v && strcmp(a, "--host") == 0) { free(cfg->host); cfg->host = xstrdup(v); i++; }
        else if (v && strcmp(a, "--port") == 0) { cfg->port = atoi(v); i++; }
        else if (v && strcmp(a, "--max-concurrent") == 0) { cfg->max_concurrent = atoi(v); i++; }
        else if (v && strcmp(a, "--max-request-bytes") == 0) { cfg->max_request_bytes = (size_t)atol(v); i++; }
        else if (v && strcmp(a, "--llm-timeout-seconds") == 0) { cfg->llm_timeout_seconds = atof(v); i++; }
        else if (v && strcmp(a, "--llm-max-tokens") == 0) { cfg->llm_max_tokens = atoi(v); i++; }
        else if (v && strcmp(a, "--llm-retries") == 0) { cfg->llm_retries = atoi(v); i++; }
        else if (v && strcmp(a, "--llm-backoff-seconds") == 0) { cfg->llm_backoff_seconds = atof(v); i++; }
        else if (v && strcmp(a, "--disable-thinking") == 0) {
            cfg->disable_thinking = parse_bool_value(v, 0);
            cfg->disable_thinking_configured = 1;
            i++;
        }
        else if (v && strcmp(a, "--allow-unguided-repair") == 0) { cfg->allow_unguided_repair = parse_bool_value(v, 1); i++; }
        else if (v && strcmp(a, "--llm-extra-payload-json") == 0) { free(cfg->llm_extra_payload_json); cfg->llm_extra_payload_json = xstrdup(v); i++; }
        else if (v && strcmp(a, "--dimension-reference-file") == 0) { free(cfg->dimension_reference_file); cfg->dimension_reference_file = xstrdup(v); i++; }
        else {
            LOG_ERROR("event=config_error error=\"unknown_or_incomplete_argument\" arg=%s", a);
            exit(2);
        }
    }
}

static int validate_config(const AppConfig *cfg) {
    if (!cfg->provider || !*cfg->provider || !cfg->model || !*cfg->model) return -1;
    if (strcmp(cfg->provider, "qwen") != 0 && strcmp(cfg->provider, "perplexity") != 0 &&
        strcmp(cfg->provider, "vllm") != 0 && strcmp(cfg->provider, "openai") != 0) return -1;
    if (cfg->port < 1 || cfg->port > 65535 || cfg->max_concurrent < 1 ||
        cfg->max_request_bytes < 1024 || cfg->llm_timeout_seconds <= 0 ||
        cfg->llm_max_tokens < 1 || cfg->llm_retries < 0 || cfg->llm_backoff_seconds < 0) return -1;
    return 0;
}

static enum MHD_Result send_json(struct MHD_Connection *connection, int status, const char *body) {
    struct MHD_Response *response = MHD_create_response_from_buffer(strlen(body), (void *)body, MHD_RESPMEM_MUST_COPY);
    MHD_add_response_header(response, "Content-Type", "application/json");
    enum MHD_Result ret = MHD_queue_response(connection, (unsigned int)status, response);
    MHD_destroy_response(response);
    return ret;
}

static enum MHD_Result send_request_json(RequestBody *rb, struct MHD_Connection *connection,
                                         int status, const char *body) {
    if (rb) rb->status = status;
    return send_json(connection, status, body);
}

static enum MHD_Result send_text(struct MHD_Connection *connection, int status,
                                 const char *body, const char *content_type) {
    struct MHD_Response *response = MHD_create_response_from_buffer(strlen(body), (void *)body, MHD_RESPMEM_MUST_COPY);
    MHD_add_response_header(response, "Content-Type", content_type);
    enum MHD_Result ret = MHD_queue_response(connection, (unsigned int)status, response);
    MHD_destroy_response(response);
    return ret;
}

static enum MHD_Result send_request_text(RequestBody *rb, struct MHD_Connection *connection,
                                         int status, const char *body, const char *content_type) {
    if (rb) rb->status = status;
    return send_text(connection, status, body, content_type);
}

static const char *docs_html(void) {
    return "<!doctype html><html><head><title>Minutes Agent API</title></head>"
           "<body><h1>Minutes Agent API</h1><p>This C runtime is self-contained. "
           "Fetch <a href=\"/openapi.json\">/openapi.json</a> for the OpenAPI contract.</p></body></html>";
}

static char *root_json(const AppConfig *cfg) {
    json_t *tasks = json_array();
    for (size_t i = 0; i < MINUTES_TASK_COUNT; i++) {
        if (task_enabled(cfg->tasks, MINUTES_TASKS[i].name)) json_array_append_new(tasks, json_string(MINUTES_TASKS[i].name));
    }
    json_t *root = json_object();
    json_object_set_new(root, "message", json_string("Flipkart Minutes Multi-Task LLM API"));
    json_object_set_new(root, "available_tasks", tasks);
    json_object_set_new(root, "provider", json_string(cfg->provider));
    json_object_set_new(root, "vllm_url", json_string(cfg->vllm_url));
    json_object_set_new(root, "model", json_string(cfg->model));
    char *out = json_dumps(root, JSON_COMPACT);
    json_decref(root);
    return out;
}

static char *health_json(const AppConfig *cfg) {
    json_t *tasks = json_array();
    json_t *defs = json_object();
    for (size_t i = 0; i < MINUTES_TASK_COUNT; i++) {
        const MinutesTaskDef *task = &MINUTES_TASKS[i];
        if (!task_enabled(cfg->tasks, task->name)) continue;
        json_array_append_new(tasks, json_string(task->name));
        json_t *def = json_object();
        json_object_set_new(def, "endpoint", json_string(task->endpoint));
        json_object_set_new(def, "model", json_string(cfg->model));
        json_object_set_new(def, "input_model", json_string(task->input_model));
        json_object_set_new(def, "output_model", json_string(task->output_model));
        json_object_set_new(def, "max_tokens", task->max_tokens ? json_integer(task->max_tokens) : json_null());
        json_object_set_new(def, "repair", json_integer(task->repair));
        json_object_set_new(def, "prepare", json_string(task->prepare));
        json_object_set_new(def, "postprocess", json_string(task->postprocess));
        json_object_set_new(defs, task->name, def);
    }
    json_t *root = json_object();
    json_object_set_new(root, "status", json_string("healthy"));
    json_object_set_new(root, "tasks", tasks);
    json_object_set_new(root, "task_definitions", defs);
    char *out = json_dumps(root, JSON_COMPACT);
    json_decref(root);
    return out;
}

static char *openapi_json(const AppConfig *cfg) {
    json_t *root = json_object();
    json_object_set_new(root, "openapi", json_string("3.1.0"));
    json_t *info = json_object();
    json_object_set_new(info, "title", json_string("Flipkart Minutes Multi-Task LLM API"));
    json_object_set_new(info, "version", json_string("0.1.0-c"));
    json_object_set_new(root, "info", info);
    json_t *paths = json_object();
    for (size_t i = 0; i < MINUTES_TASK_COUNT; i++) {
        const MinutesTaskDef *task = &MINUTES_TASKS[i];
        if (!task_enabled(cfg->tasks, task->name)) continue;
        json_error_t err;
        json_t *in_schema = json_loads(task->input_schema_json, 0, &err);
        json_t *out_schema = json_loads(task->response_schema_json, 0, &err);
        json_t *post = json_object();
        json_object_set_new(post, "summary", json_string(task->name));
        json_t *content = json_object();
        json_t *media = json_object();
        json_object_set_new(media, "schema", in_schema ? in_schema : json_object());
        json_object_set_new(content, "application/json", media);
        json_t *request_body = json_object();
        json_object_set_new(request_body, "content", content);
        json_object_set_new(post, "requestBody", request_body);
        json_t *responses = json_object();
        json_t *ok = json_object();
        json_t *ok_content = json_object();
        json_t *ok_media = json_object();
        json_object_set_new(ok_media, "schema", out_schema ? out_schema : json_object());
        json_object_set_new(ok_content, "application/json", ok_media);
        json_object_set_new(ok, "description", json_string("Successful Response"));
        json_object_set_new(ok, "content", ok_content);
        json_object_set_new(responses, "200", ok);
        json_object_set_new(post, "responses", responses);
        json_t *path = json_object();
        json_object_set_new(path, "post", post);
        json_object_set_new(paths, task->endpoint, path);
    }
    json_object_set_new(root, "paths", paths);
    char *out = json_dumps(root, JSON_COMPACT);
    json_decref(root);
    return out;
}

static size_t utf8_length(const char *text) {
    size_t length = 0;
    for (const unsigned char *p = (const unsigned char *)(text ? text : ""); *p; p++) {
        if ((*p & 0xc0) != 0x80) length++;
    }
    return length;
}

static int validate_task_limits(const MinutesTaskDef *task, json_t *input, char *error, size_t error_size) {
    size_t text_length = 0;
    if (strcmp(task->name, "dimension_summary") == 0) {
        json_t *dimensions = json_object_get(input, "dimensions");
        size_t i;
        json_t *dimension;
        json_array_foreach(dimensions, i, dimension) {
            json_t *key = json_object_get(dimension, "key");
            if (json_is_string(key)) text_length += utf8_length(json_string_value(key));
            json_t *values = json_object_get(dimension, "value");
            size_t j;
            json_t *value;
            json_array_foreach(values, j, value) {
                if (json_is_string(value)) text_length += utf8_length(json_string_value(value));
                else if (json_is_true(value)) text_length += 4;
                else if (json_is_false(value)) text_length += 5;
            }
        }
        if (text_length > 7000) {
            snprintf(error, error_size, "Dimension names and values are too large for the 8K model context");
            return -1;
        }
    } else if (strcmp(task->name, "purchase_behavior_summary") == 0) {
        json_t *verticals = json_object_get(input, "verticals");
        size_t i;
        json_t *vertical;
        json_array_foreach(verticals, i, vertical) {
            json_t *name = json_object_get(vertical, "vertical");
            if (json_is_string(name)) text_length += utf8_length(json_string_value(name));
            json_t *products = json_object_get(vertical, "products");
            size_t j;
            json_t *product;
            json_array_foreach(products, j, product) {
                json_t *title = json_object_get(product, "title");
                json_t *type = json_object_get(product, "type");
                if (json_is_string(title)) text_length += utf8_length(json_string_value(title));
                if (json_is_string(type)) text_length += utf8_length(json_string_value(type));
            }
        }
        if (text_length > 16000) {
            snprintf(error, error_size, "Vertical and product text is too large for the 8K model context");
            return -1;
        }
    }
    return 0;
}

static enum MHD_Result handle_task(AppState *state, RequestBody *rb, struct MHD_Connection *connection,
                                   const MinutesTaskDef *task, const char *body) {
    json_error_t jerr;
    json_t *input = json_loads(body && *body ? body : "{}", 0, &jerr);
    if (!input) {
        char *err = http_error_json(task->name, "parse_error", jerr.text);
        enum MHD_Result r = send_request_json(rb, connection, 422, err);
        free(err);
        return r;
    }

    json_t *input_schema = json_loads(task->input_schema_json, 0, &jerr);
    char verr[1024];
    schema_apply_defaults(input_schema, input_schema, input);
    if (schema_validate(input_schema, input_schema, input, verr, sizeof(verr)) != 0) {
        char *err = http_error_json(task->name, "validation_error", verr);
        enum MHD_Result r = send_request_json(rb, connection, 422, err);
        free(err);
        json_decref(input_schema);
        json_decref(input);
        return r;
    }
    if (validate_task_limits(task, input, verr, sizeof(verr)) != 0) {
        char *err = http_error_json(task->name, "validation_error", verr);
        enum MHD_Result r = send_request_json(rb, connection, 422, err);
        free(err);
        json_decref(input_schema);
        json_decref(input);
        return r;
    }
    json_decref(input_schema);

    char *prep_error = NULL;
    json_t *prepared = prepare_input_for_task(task, input, &state->cfg, &prep_error);
    json_decref(input);
    if (!prepared) {
        char *err = http_error_json(task->name, "preprocess_error", prep_error);
        enum MHD_Result r = send_request_json(rb, connection, 500, err);
        free(prep_error);
        free(err);
        return r;
    }

    const char *instruction = task->instruction;
    char *task_instruction = NULL;
    if (strcmp(task->name, "location_global_profile") == 0) {
        json_t *expansions = json_object_get(prepared, "approved_category_expansions");
        char *expansion_json = json_dumps(expansions, JSON_INDENT(2));
        if (asprintf(&task_instruction,
                     "%s\n\n"
                     "Mandatory approved expansions (cover every row):\n%s\n"
                     "`approved_category_expansions` is mandatory, not optional context. "
                     "For EACH listed expansion, return one mission query and one product query "
                     "for its target category and intent. At least one of that entry's "
                     "`required_product_query_terms` must appear literally in BOTH queries. "
                     "Cover every entry, including the last one; do not stop after the first. "
                     "Before returning JSON, compare both query arrays against every listed "
                     "entry and add any missing target. Do not invent additional expansions.",
                     task->instruction, expansion_json ? expansion_json : "[]") >= 0) {
            instruction = task_instruction;
        }
        free(expansion_json);
    }

    json_t *final = NULL;
    char *last_error = NULL;
    char *retry_feedback = NULL;
    int attempts = task->postprocess_retries >= 0 ? task->postprocess_retries : 0;
    for (int attempt = 0; attempt <= attempts; attempt++) {
        free(last_error);
        last_error = NULL;
        char *attempt_instruction = NULL;
        const char *call_instruction = instruction;
        if (retry_feedback && strcmp(task->name, "location_global_profile") == 0 &&
            asprintf(&attempt_instruction,
                     "%s\n\nThe previous output failed validation: %s. "
                     "Correct this specific failure in the new JSON output.",
                     instruction, retry_feedback) >= 0) {
            call_instruction = attempt_instruction;
        }
        json_t *llm_result = alfred_task_do_with_extra_and_timeout(
            &state->server, call_instruction, task->output_model, task->output_schema_json,
            prepared, task->max_tokens, task->repair, state->cfg.llm_timeout_seconds,
            task->request_extra_json, &last_error);
        free(attempt_instruction);
        if (!llm_result) break;

        char *post_error = NULL;
        json_t *processed = post_process_result(task, llm_result, prepared, &state->cfg, &post_error);
        if (processed) {
            final = processed;
            json_decref(llm_result);
            break;
        }
        if (attempt >= attempts) {
            last_error = post_error ? post_error : xstrdup("postprocess failed");
            json_decref(llm_result);
            break;
        }
        if (strcmp(task->name, "location_global_profile") == 0) {
            free(retry_feedback);
            retry_feedback = xstrdup(post_error ? post_error : "postprocess failed");
        }
        json_t *rejected = json_deep_copy(llm_result);
        json_t *prev = json_object();
        json_object_set_new(prev, "reason", json_string(post_error ? post_error : "postprocess failed"));
        json_object_set_new(prev, "output", rejected);
        json_object_set_new(prepared, "previous_output_rejected", prev);
        free(post_error);
        json_decref(llm_result);
    }

    free(retry_feedback);
    free(task_instruction);
    json_decref(prepared);
    if (!final) {
        char *err = http_error_json(task->name, "llm_error", last_error ? last_error : "Failed to process task");
        enum MHD_Result r = send_request_json(rb, connection, 502, err);
        free(last_error);
        free(err);
        return r;
    }
    free(last_error);

    json_t *response = apply_response_transform(task, final);
    json_decref(final);
    json_t *response_schema = json_loads(task->response_schema_json, 0, &jerr);
    schema_apply_defaults(response_schema, response_schema, response);
    if (schema_validate(response_schema, response_schema, response, verr, sizeof(verr)) != 0) {
        char *err = http_error_json(task->name, "validation_error", verr);
        enum MHD_Result r = send_request_json(rb, connection, 502, err);
        free(err);
        json_decref(response_schema);
        json_decref(response);
        return r;
    }
    json_decref(response_schema);

    char *out = json_dumps(response, JSON_COMPACT);
    json_decref(response);
    enum MHD_Result r = send_request_json(rb, connection, 200, out);
    free(out);
    return r;
}

static void request_completed(void *cls, struct MHD_Connection *connection,
                              void **con_cls, enum MHD_RequestTerminationCode toe) {
    (void)cls;
    (void)connection;
    RequestBody *rb = *con_cls;
    if (rb) {
        double duration_ms = rb->started_at > 0 ? (now_seconds() - rb->started_at) * 1000.0 : 0.0;
        LOG_INFO("event=request_complete method=%s path=%s status=%d duration_ms=%.2f request_bytes=%zu termination=%d",
                 rb->method ? rb->method : "-", rb->url ? rb->url : "-",
                 rb->status ? rb->status : 0, duration_ms, rb->len, (int)toe);
        free(rb->body);
        free(rb->method);
        free(rb->url);
        free(rb);
        *con_cls = NULL;
    }
}

static enum MHD_Result handle_request(void *cls, struct MHD_Connection *connection,
                                      const char *url, const char *method,
                                      const char *version, const char *upload_data,
                                      size_t *upload_data_size, void **con_cls) {
    (void)version;
    AppState *state = cls;
    if (*con_cls == NULL) {
        RequestBody *rb = calloc(1, sizeof(*rb));
        if (!rb) return MHD_NO;
        rb->method = xstrdup(method ? method : "");
        rb->url = xstrdup(url ? url : "");
        rb->started_at = now_seconds();
        *con_cls = rb;
        return MHD_YES;
    }
    RequestBody *rb = *con_cls;

    if (strcmp(method, "POST") == 0 && *upload_data_size > 0) {
        if (rb->len + *upload_data_size > state->cfg.max_request_bytes) {
            rb->too_large = 1;
            *upload_data_size = 0;
            return MHD_YES;
        }
        char *next = realloc(rb->body, rb->len + *upload_data_size + 1);
        if (!next) return MHD_NO;
        rb->body = next;
        memcpy(rb->body + rb->len, upload_data, *upload_data_size);
        rb->len += *upload_data_size;
        rb->body[rb->len] = '\0';
        *upload_data_size = 0;
        return MHD_YES;
    }
    if (rb->too_large) return send_request_json(rb, connection, 413, "{\"detail\":\"Request body too large\"}");

    if (strcmp(method, "GET") == 0 && strcmp(url, "/") == 0) {
        char *out = root_json(&state->cfg);
        enum MHD_Result r = send_request_json(rb, connection, 200, out);
        free(out);
        return r;
    }
    if (strcmp(method, "GET") == 0 && strcmp(url, "/health") == 0) {
        char *out = health_json(&state->cfg);
        enum MHD_Result r = send_request_json(rb, connection, 200, out);
        free(out);
        return r;
    }
    if (strcmp(method, "GET") == 0 && strcmp(url, "/openapi.json") == 0) {
        char *out = openapi_json(&state->cfg);
        enum MHD_Result r = send_request_json(rb, connection, 200, out);
        free(out);
        return r;
    }
    if (strcmp(method, "GET") == 0 && strcmp(url, "/docs") == 0) {
        return send_request_text(rb, connection, 200, docs_html(), "text/html; charset=utf-8");
    }
    if (strcmp(method, "GET") == 0 && strcmp(url, "/redoc") == 0) {
        return send_request_text(rb, connection, 200, docs_html(), "text/html; charset=utf-8");
    }
    if (strcmp(method, "POST") == 0) {
        const MinutesTaskDef *task = find_task_by_endpoint(url, state->cfg.tasks);
        if (!task) return send_request_json(rb, connection, 404, "{\"detail\":\"Not Found\"}");
        return handle_task(state, rb, connection, task, rb->body ? rb->body : "{}");
    }
    return send_request_json(rb, connection, 405, "{\"detail\":\"Method Not Allowed\"}");
}

int main(int argc, char **argv) {
    AppState state;
    memset(&state, 0, sizeof(state));
    config_init(&state.cfg);
    parse_args(&state.cfg, argc, argv);

    if (state.cfg.list_tasks) {
        printf("Available tasks:\n");
        for (size_t i = 0; i < MINUTES_TASK_COUNT; i++) printf("  - %s\n", MINUTES_TASKS[i].name);
        config_destroy(&state.cfg);
        return 0;
    }
    if (state.cfg.reload) LOG_WARN("event=reload_ignored message=\"--reload is accepted for compatibility but unsupported\"");
    if (!state.cfg.disable_thinking_configured) state.cfg.disable_thinking = strcmp(state.cfg.provider, "qwen") == 0;
    if (!state.cfg.llm_extra_payload_json || !*state.cfg.llm_extra_payload_json) {
        free(state.cfg.llm_extra_payload_json);
        state.cfg.llm_extra_payload_json = xstrdup(strcmp(state.cfg.provider, "qwen") == 0 ? "{\"repetition_penalty\":1.1}" : "");
    }
    if (validate_config(&state.cfg) != 0) {
        LOG_ERROR("event=config_error error=\"invalid_configuration\"");
        config_destroy(&state.cfg);
        return 2;
    }

    const char *base_url = strcmp(state.cfg.provider, "perplexity") == 0 ? state.cfg.perplexity_url : state.cfg.vllm_url;
    const char *api_key = getenv("MINUTES_AGENT_API_KEY");
    if ((!api_key || !*api_key) && strcmp(state.cfg.provider, "perplexity") == 0) api_key = getenv("PERPLEXITY_API_KEY");
    if (strcmp(state.cfg.provider, "perplexity") == 0 && (!api_key || !*api_key)) {
        LOG_ERROR("event=config_error provider=perplexity error=\"missing_perplexity_api_key\"");
        config_destroy(&state.cfg);
        return 1;
    }
    char *alfred_error = NULL;
    if (alfred_server_init(&state.server, base_url, state.cfg.model, api_key,
                           state.cfg.max_concurrent, state.cfg.llm_timeout_seconds,
                           state.cfg.llm_max_tokens, state.cfg.llm_retries, state.cfg.llm_backoff_seconds,
                           state.cfg.disable_thinking, state.cfg.allow_unguided_repair,
                           state.cfg.llm_extra_payload_json, &alfred_error) != 0) {
        LOG_ERROR("event=alfred_init_failed error=\"%s\"", alfred_error ? alfred_error : "unknown");
        free(alfred_error);
        config_destroy(&state.cfg);
        return 1;
    }

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    struct sockaddr_in bind_addr;
    memset(&bind_addr, 0, sizeof(bind_addr));
    bind_addr.sin_family = AF_INET;
    bind_addr.sin_port = htons((uint16_t)state.cfg.port);
    if (strcmp(state.cfg.host, "0.0.0.0") == 0) bind_addr.sin_addr.s_addr = htonl(INADDR_ANY);
    else if (inet_pton(AF_INET, state.cfg.host, &bind_addr.sin_addr) != 1) {
        LOG_ERROR("event=config_error error=\"invalid_ipv4_host\" host=%s", state.cfg.host);
        alfred_server_destroy(&state.server);
        config_destroy(&state.cfg);
        return 1;
    }

    struct MHD_Daemon *daemon = MHD_start_daemon(
        MHD_USE_INTERNAL_POLLING_THREAD | MHD_USE_THREAD_PER_CONNECTION,
        (uint16_t)state.cfg.port,
        NULL, NULL,
        &handle_request, &state,
        MHD_OPTION_SOCK_ADDR, &bind_addr,
        MHD_OPTION_CONNECTION_LIMIT, (unsigned int)state.cfg.max_concurrent,
        MHD_OPTION_NOTIFY_COMPLETED, request_completed, NULL,
        MHD_OPTION_END);
    if (!daemon) {
        LOG_ERROR("event=http_server_start_failed host=%s port=%d", state.cfg.host, state.cfg.port);
        alfred_server_destroy(&state.server);
        config_destroy(&state.cfg);
        return 1;
    }

    LOG_INFO("event=service_ready host=%s port=%d model=%s tasks=\"%s\"",
             state.cfg.host, state.cfg.port, state.cfg.model, state.cfg.tasks);
    while (keep_running) sleep(1);
    LOG_INFO("event=service_stop");
    MHD_stop_daemon(daemon);
    alfred_server_destroy(&state.server);
    config_destroy(&state.cfg);
    return 0;
}
