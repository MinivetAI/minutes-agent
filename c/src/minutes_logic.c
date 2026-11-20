#define _GNU_SOURCE
#include "minutes_logic.h"

#include <ctype.h>
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

typedef struct {
    char *data;
    size_t len;
} StrBuf;

static void sb_append(StrBuf *sb, const char *s) {
    if (!s) return;
    size_t n = strlen(s);
    char *next = realloc(sb->data, sb->len + n + 1);
    if (!next) abort();
    sb->data = next;
    memcpy(sb->data + sb->len, s, n + 1);
    sb->len += n;
}

static void sb_appendf(StrBuf *sb, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    char *tmp = NULL;
    if (vasprintf(&tmp, fmt, ap) < 0) abort();
    va_end(ap);
    sb_append(sb, tmp);
    free(tmp);
}

static char *sb_take(StrBuf *sb) {
    if (!sb->data) return xstrdup("");
    char *out = sb->data;
    sb->data = NULL;
    sb->len = 0;
    return out;
}

char *xstrdup(const char *s) {
    char *out = strdup(s ? s : "");
    if (!out) abort();
    return out;
}

const char *env_default(const char *name, const char *fallback) {
    const char *v = getenv(name);
    return v && *v ? v : fallback;
}

int env_int_default(const char *name, int fallback) {
    const char *v = getenv(name);
    return v && *v ? atoi(v) : fallback;
}

double env_double_default(const char *name, double fallback) {
    const char *v = getenv(name);
    return v && *v ? atof(v) : fallback;
}

int env_bool_default(const char *name, int fallback) {
    const char *v = getenv(name);
    if (!v || !*v) return fallback;
    char b[16];
    snprintf(b, sizeof(b), "%s", v);
    for (char *p = b; *p; p++) *p = (char)tolower((unsigned char)*p);
    return strcmp(b, "1") == 0 || strcmp(b, "true") == 0 || strcmp(b, "yes") == 0 ||
           strcmp(b, "y") == 0 || strcmp(b, "on") == 0;
}

void load_dotenv_file(const char *path) {
    FILE *f = fopen(path ? path : ".env", "r");
    if (!f) return;
    char line[8192];
    while (fgets(line, sizeof(line), f)) {
        char *p = line;
        while (isspace((unsigned char)*p)) p++;
        if (*p == '#' || *p == '\0') continue;
        char *eq = strchr(p, '=');
        if (!eq) continue;
        *eq = '\0';
        char *key = p;
        char *val = eq + 1;
        char *end = key + strlen(key);
        while (end > key && isspace((unsigned char)end[-1])) *--end = '\0';
        while (isspace((unsigned char)*val)) val++;
        end = val + strlen(val);
        while (end > val && (end[-1] == '\n' || end[-1] == '\r' || isspace((unsigned char)end[-1]))) *--end = '\0';
        if ((*val == '"' && end > val && end[-1] == '"') || (*val == '\'' && end > val && end[-1] == '\'')) {
            val++;
            end[-1] = '\0';
        }
        if (getenv(key) == NULL) setenv(key, val, 0);
    }
    fclose(f);
}

const MinutesTaskDef *find_task_by_name(const char *name) {
    for (size_t i = 0; i < MINUTES_TASK_COUNT; i++) {
        if (strcmp(MINUTES_TASKS[i].name, name) == 0) return &MINUTES_TASKS[i];
    }
    return NULL;
}

int task_enabled(const char *enabled_csv, const char *task_name) {
    if (!enabled_csv || !*enabled_csv) return 0;
    char *copy = xstrdup(enabled_csv);
    int found = 0;
    for (char *tok = strtok(copy, ","); tok; tok = strtok(NULL, ",")) {
        while (isspace((unsigned char)*tok)) tok++;
        char *end = tok + strlen(tok);
        while (end > tok && isspace((unsigned char)end[-1])) *--end = '\0';
        if (strcmp(tok, task_name) == 0) {
            found = 1;
            break;
        }
    }
    free(copy);
    return found;
}

const MinutesTaskDef *find_task_by_endpoint(const char *endpoint, const char *enabled_csv) {
    for (size_t i = 0; i < MINUTES_TASK_COUNT; i++) {
        if (strcmp(MINUTES_TASKS[i].endpoint, endpoint) == 0 && task_enabled(enabled_csv, MINUTES_TASKS[i].name)) {
            return &MINUTES_TASKS[i];
        }
    }
    return NULL;
}

char *json_dumps_compact(json_t *value) {
    return json_dumps(value, JSON_COMPACT);
}

char *http_error_json(const char *task, const char *error_type, const char *message) {
    json_t *detail = json_object();
    json_object_set_new(detail, "task", json_string(task ? task : ""));
    json_object_set_new(detail, "error_type", json_string(error_type ? error_type : "error"));
    json_object_set_new(detail, "message", json_string(message ? message : ""));
    json_t *root = json_object();
    json_object_set_new(root, "detail", detail);
    char *out = json_dumps(root, JSON_COMPACT);
    json_decref(root);
    return out;
}

static const char *json_string_or_empty(json_t *obj, const char *key) {
    json_t *v = json_is_object(obj) ? json_object_get(obj, key) : NULL;
    return json_is_string(v) ? json_string_value(v) : "";
}

static json_t *object_get_path(json_t *obj, const char *key) {
    return json_is_object(obj) ? json_object_get(obj, key) : NULL;
}

static char *lower_copy(const char *s) {
    char *out = xstrdup(s ? s : "");
    for (char *p = out; *p; p++) *p = (char)tolower((unsigned char)*p);
    return out;
}

static char *upper_copy(const char *s) {
    char *out = xstrdup(s ? s : "");
    for (char *p = out; *p; p++) *p = (char)toupper((unsigned char)*p);
    return out;
}

static int word_boundary(char c) {
    return !isalnum((unsigned char)c) && c != '_';
}

static int contains_word(const char *haystack_lower, const char *needle_lower) {
    size_t n = strlen(needle_lower);
    if (n == 0) return 0;
    const char *p = haystack_lower;
    while ((p = strstr(p, needle_lower))) {
        char before = p == haystack_lower ? '\0' : p[-1];
        char after = p[n];
        if ((p == haystack_lower || word_boundary(before)) && (after == '\0' || word_boundary(after))) return 1;
        p += n;
    }
    return 0;
}

static int keyword_matches(const char *query_lower, const char *keyword) {
    char *copy = lower_copy(keyword);
    int ok = 1;
    for (char *tok = strtok(copy, "^"); tok; tok = strtok(NULL, "^")) {
        while (isspace((unsigned char)*tok)) tok++;
        char *end = tok + strlen(tok);
        while (end > tok && isspace((unsigned char)end[-1])) *--end = '\0';
        if (!*tok || !contains_word(query_lower, tok)) {
            ok = 0;
            break;
        }
    }
    free(copy);
    return ok;
}

static char *retrieve_keyword_context(const char *path, const char *query) {
    json_error_t err;
    json_t *root = json_load_file(path, 0, &err);
    if (!json_is_object(root)) {
        json_decref(root);
        return NULL;
    }
    char *query_lower = lower_copy(query);
    StrBuf out = {0};
    json_t *seen = json_array();
    const char *entry_key;
    json_t *entry;
    json_object_foreach(root, entry_key, entry) {
        json_t *keywords = json_object_get(entry, "keywords");
        json_t *context = json_object_get(entry, "context");
        if (!json_is_string(context) || !json_string_value(context)[0]) continue;
        int matched = 0;
        const char *matched_keyword = entry_key;
        if (json_is_array(keywords)) {
            size_t i;
            json_t *kw;
            json_array_foreach(keywords, i, kw) {
                if (json_is_string(kw) && keyword_matches(query_lower, json_string_value(kw))) {
                    matched_keyword = json_string_value(kw);
                    matched = 1;
                    break;
                }
            }
        } else if (keyword_matches(query_lower, entry_key)) {
            matched = 1;
        }
        if (!matched) continue;
        int duplicate = 0;
        size_t j;
        json_t *s;
        json_array_foreach(seen, j, s) {
            if (strcmp(json_string_value(s), json_string_value(context)) == 0) {
                duplicate = 1;
                break;
            }
        }
        if (duplicate) continue;
        char *kw_upper = upper_copy(matched_keyword);
        if (out.len) sb_append(&out, "\n");
        sb_appendf(&out, "- %s: %s", kw_upper, json_string_value(context));
        free(kw_upper);
        json_array_append_new(seen, json_string(json_string_value(context)));
    }
    free(query_lower);
    json_decref(seen);
    json_decref(root);
    return out.len ? sb_take(&out) : NULL;
}

static char *clean_text(const char *value) {
    if (!value) return xstrdup("");
    StrBuf out = {0};
    for (const char *p = value; *p;) {
        if (strncmp(p, "http://", 7) == 0 || strncmp(p, "https://", 8) == 0) {
            while (*p && !isspace((unsigned char)*p) && *p != ')') p++;
            continue;
        }
        if (*p == '[') {
            const char *close = strchr(p, ']');
            if (close && close[1] == '(' && (strncmp(close + 2, "http://", 7) == 0 || strncmp(close + 2, "https://", 8) == 0)) {
                const char *end = strchr(close + 2, ')');
                if (end) {
                    p = end + 1;
                    continue;
                }
            }
        }
        if (isspace((unsigned char)*p)) {
            if (out.len && out.data[out.len - 1] != ' ') sb_append(&out, " ");
            p++;
            continue;
        }
        char tmp[2] = {*p++, '\0'};
        sb_append(&out, tmp);
    }
    while (out.len && out.data[out.len - 1] == ' ') out.data[--out.len] = '\0';
    return sb_take(&out);
}

static char *clean_json_text(json_t *obj, const char *key) {
    return clean_text(json_string_or_empty(obj, key));
}

static char *humanize_catalog_value(json_t *value) {
    const char *s = json_is_string(value) ? json_string_value(value) : "";
    StrBuf out = {0};
    for (size_t i = 0; s[i]; i++) {
        char c = s[i];
        char prev = i ? s[i - 1] : '\0';
        char next = s[i + 1];
        if (c == '_' || c == '-') {
            sb_append(&out, " ");
        } else if (c == 'X' && prev && islower((unsigned char)prev) && next && isupper((unsigned char)next)) {
            sb_append(&out, " / ");
        } else {
            if (i > 0 && isupper((unsigned char)c) &&
                (islower((unsigned char)prev) || isdigit((unsigned char)prev))) {
                sb_append(&out, " ");
            }
            char tmp[2] = {c, '\0'};
            sb_append(&out, tmp);
        }
    }
    char *raw = sb_take(&out);
    char *cleaned = clean_text(raw);
    free(raw);
    return cleaned;
}

static char *humanize_field(json_t *obj, const char *key) {
    return humanize_catalog_value(object_get_path(obj, key));
}

static char *label_key(const char *key) {
    StrBuf out = {0};
    int first = 1;
    for (const char *p = key; *p; p++) {
        char c = *p == '_' ? ' ' : *p;
        if (first && isalpha((unsigned char)c)) c = (char)toupper((unsigned char)c);
        sb_appendf(&out, "%c", c);
        first = 0;
    }
    return sb_take(&out);
}

static int is_empty_json(json_t *v) {
    return !v || json_is_null(v) || (json_is_string(v) && !json_string_value(v)[0]) ||
           (json_is_array(v) && json_array_size(v) == 0) ||
           (json_is_object(v) && json_object_size(v) == 0);
}

static char *json_scalar_text(json_t *v) {
    if (json_is_string(v)) return xstrdup(json_string_value(v));
    if (json_is_integer(v) || json_is_real(v) || json_is_boolean(v) || json_is_null(v)) {
        char *dump = json_dumps(v, JSON_COMPACT | JSON_ENCODE_ANY);
        return dump ? dump : xstrdup("");
    }
    return xstrdup("");
}

static char *render_readable(json_t *value, int indent);

static char *render_object(json_t *value, int indent) {
    StrBuf out = {0};
    const char *key;
    json_t *child;
    json_object_foreach(value, key, child) {
        if (is_empty_json(child)) continue;
        if (out.len) sb_append(&out, "\n");
        char *label = label_key(key);
        for (int i = 0; i < indent; i++) sb_append(&out, " ");
        if (json_is_object(child) || json_is_array(child)) {
            sb_appendf(&out, "%s:", label);
            char *rendered = render_readable(child, indent + 2);
            if (rendered[0]) {
                sb_append(&out, "\n");
                sb_append(&out, rendered);
            }
            free(rendered);
        } else {
            char *display = (strcmp(key, "category") == 0 || strcmp(key, "product_type") == 0)
                ? humanize_catalog_value(child)
                : json_scalar_text(child);
            sb_appendf(&out, "%s: %s", label, display);
            free(display);
        }
        free(label);
    }
    return sb_take(&out);
}

static char *render_array(json_t *value, int indent) {
    StrBuf out = {0};
    size_t i;
    json_t *item;
    json_array_foreach(value, i, item) {
        if (is_empty_json(item)) continue;
        if (out.len) sb_append(&out, "\n");
        for (int j = 0; j < indent; j++) sb_append(&out, " ");
        if (json_is_object(item)) {
            char *rendered = render_readable(item, indent + 2);
            char *first = rendered;
            while (*first == ' ') first++;
            char *newline = strchr(rendered, '\n');
            if (newline) {
                *newline = '\0';
                sb_appendf(&out, "- %s\n%s", first, newline + 1);
            } else {
                sb_appendf(&out, "- %s", first);
            }
            free(rendered);
        } else {
            char *display = json_scalar_text(item);
            sb_appendf(&out, "- %s", display);
            free(display);
        }
    }
    return sb_take(&out);
}

static char *render_readable(json_t *value, int indent) {
    if (json_is_object(value)) return render_object(value, indent);
    if (json_is_array(value)) return render_array(value, indent);
    char *display = json_scalar_text(value);
    StrBuf out = {0};
    for (int i = 0; i < indent; i++) sb_append(&out, " ");
    sb_append(&out, display);
    free(display);
    return sb_take(&out);
}

static void object_set_string_take(json_t *obj, const char *key, char *value) {
    json_object_set_new(obj, key, json_string(value ? value : ""));
    free(value);
}

static json_t *project_object_fields(json_t *input, const char *const *fields) {
    json_t *out = json_object();
    for (size_t i = 0; fields[i]; i++) {
        json_t *value = object_get_path(input, fields[i]);
        if (value) json_object_set(out, fields[i], value);
    }
    return out;
}

static json_t *project_running_category_profile(json_t *profile) {
    static const char *const fields[] = {
        "category_name", "summary_text", "preferences", "daypart_understanding",
        "substitution_text", "change_since_last_text", "uncertainty_text", NULL
    };
    return project_object_fields(profile, fields);
}

static json_t *project_running_basket_profile(json_t *profile) {
    static const char *const fields[] = {
        "summary_text", "basket_relationships", "value_text", "basket_size_segment",
        "large_basket_tendency", "multi_quantity_tendency", "daypart_understanding",
        "day_type_understanding", "change_since_last_text", "uncertainty_text", NULL
    };
    return project_object_fields(profile, fields);
}

static json_t *project_running_global_category(json_t *profile) {
    static const char *const fields[] = {
        "category_name", "summary_text", "substitution_text", "uncertainty_text", NULL
    };
    json_t *out = project_object_fields(profile, fields);
    json_t *preferences = object_get_path(profile, "preferences");
    json_t *brands = object_get_path(preferences, "brands");
    if (!brands) brands = json_array();
    else json_incref(brands);
    json_object_set_new(out, "brands", brands);
    return out;
}

static json_t *project_running_global_basket(json_t *profile) {
    static const char *const fields[] = {
        "summary_text", "basket_relationships", "value_text", "basket_size_segment",
        "large_basket_tendency", "multi_quantity_tendency", "daypart_understanding",
        "day_type_understanding", "uncertainty_text", NULL
    };
    return project_object_fields(profile, fields);
}

static char *render_clean_bullet_list(json_t *items) {
    StrBuf out = {0};
    size_t i;
    json_t *item;
    json_array_foreach(items, i, item) {
        char *clean = clean_text(json_is_string(item) ? json_string_value(item) : "");
        if (*clean) {
            if (out.len) sb_append(&out, "\n");
            sb_appendf(&out, "- %s", clean);
        }
        free(clean);
    }
    return sb_take(&out);
}

static char *join_json_values(json_t *items, const char *separator, const char *fallback) {
    StrBuf out = {0};
    size_t i;
    json_t *item;
    json_array_foreach(items, i, item) {
        if (!json_is_string(item) || !json_string_value(item)[0]) continue;
        if (out.len) sb_append(&out, separator);
        sb_append(&out, json_string_value(item));
    }
    if (!out.len && fallback) sb_append(&out, fallback);
    return sb_take(&out);
}

static json_t *prepare_product_knowledge(json_t *input) {
    json_t *facts = json_object();
    object_set_string_take(facts, "product_title", clean_json_text(input, "product_title"));
    object_set_string_take(facts, "brand", clean_json_text(input, "brand"));
    const char *cat_fields[] = {"vertical_name", "analytic_super_category", "analytic_category", "analytic_sub_category", NULL};
    for (int i = 0; cat_fields[i]; i++) {
        if (!is_empty_json(object_get_path(input, cat_fields[i]))) object_set_string_take(facts, cat_fields[i], humanize_field(input, cat_fields[i]));
    }
    const char *text_fields[] = {"description", "rich_product_description", "variant", "type", "size", "quantity", "pack_of", "material", "color", "ideal_for", "sales_package", NULL};
    for (int i = 0; text_fields[i]; i++) object_set_string_take(facts, text_fields[i], clean_json_text(input, text_fields[i]));
    char *facts_text = render_readable(facts, 0);
    json_decref(facts);

    StrBuf limits = {0};
    if (is_empty_json(object_get_path(input, "ideal_for"))) sb_append(&limits, "- Not supplied: buyer demographics or household type");
    char *desc = clean_json_text(input, "description");
    char *rich = clean_json_text(input, "rich_product_description");
    char *joined = NULL;
    asprintf(&joined, "%s %s", desc, rich);
    char *lower = lower_copy(joined);
    if (!strstr(lower, "protein") && !strstr(lower, "calcium") && !strstr(lower, "nutrition") &&
        !strstr(lower, "fat") && !strstr(lower, "ingredient") && !strstr(lower, "composition")) {
        if (limits.len) sb_append(&limits, "\n");
        sb_append(&limits, "- Not supplied: nutrition, ingredients, composition, or benefits");
    }
    if (limits.len) sb_append(&limits, "\n");
    sb_append(&limits, "- Not supplied: price or value tier\n- Not supplied: observed buyer intent, urgency, stockout, daypart, or routine");
    free(desc);
    free(rich);
    free(joined);
    free(lower);

    json_t *out = json_object();
    json_object_set_new(out, "catalog_facts", json_string(facts_text));
    free(facts_text);
    json_object_set_new(out, "explicit_grounding_limits", json_string(limits.data ? limits.data : ""));
    free(limits.data);
    return out;
}

static json_t *product_projection(json_t *product, int location) {
    json_t *p = json_object();
    const char *name = json_string_or_empty(product, "product_name");
    json_object_set_new(p, location ? "product_name" : "product_name", json_string(name));
    object_set_string_take(p, "brand", clean_json_text(product, "brand"));
    object_set_string_take(p, "type", humanize_field(product, "type"));
    object_set_string_take(p, "brand_category", clean_json_text(product, "brand_category"));
    object_set_string_take(p, "brand_tier", clean_json_text(product, "brand_tier"));
    object_set_string_take(p, "price_tier", clean_json_text(product, "price_tier"));
    object_set_string_take(p, "pack_size", clean_json_text(product, "pack_size"));
    if (json_object_get(product, "ordered_quantity")) json_object_set(p, "ordered_quantity", json_object_get(product, "ordered_quantity"));
    if (location) {
        if (json_object_get(product, "order_count")) json_object_set(p, "order_count", json_object_get(product, "order_count"));
        if (json_object_get(product, "buyer_count")) json_object_set(p, "buyer_count", json_object_get(product, "buyer_count"));
    }
    object_set_string_take(p, "product_description", clean_json_text(product, "product_description"));
    return p;
}

static char *commercial_source_text(json_t *products) {
    const char *fields[] = {"brand_category", "brand_tier", "price_tier", NULL};
    const char *allowed[][8] = {
        {"national", "d2c", "cheap", "local", NULL},
        {"value", "mass", "mass_premium", "premium", NULL},
        {"low", "mid", "high", NULL},
    };
    StrBuf out = {0};
    for (int f = 0; fields[f]; f++) {
        const char *observed = NULL;
        int count = 0;
        size_t i;
        json_t *p;
        json_array_foreach(products, i, p) {
            const char *raw = json_string_or_empty(p, fields[f]);
            if (!*raw) continue;
            char *lower = lower_copy(raw);
            int ok = 0;
            for (int a = 0; allowed[f][a]; a++) ok = ok || strcmp(lower, allowed[f][a]) == 0;
            if (ok && (!observed || strcmp(observed, lower) != 0)) {
                observed = observed ? "__multiple__" : xstrdup(lower);
                count++;
            }
            free(lower);
        }
        if (f) sb_append(&out, "; ");
        sb_appendf(&out, "%s=%s", fields[f], count == 1 && observed && strcmp(observed, "__multiple__") != 0 ? observed : "not_observed");
        if (observed && strcmp(observed, "__multiple__") != 0) free((char *)observed);
    }
    return sb_take(&out);
}

static json_t *prepare_feed_category_daypart(json_t *input, int location) {
    json_t *products = json_array();
    json_t *in_products = object_get_path(input, "products");
    size_t i;
    json_t *p;
    json_array_foreach(in_products, i, p) json_array_append_new(products, product_projection(p, location));
    char *products_text = render_readable(products, 0);
    char *comm = commercial_source_text(in_products);
    json_t *out = json_object();
    object_set_string_take(out, "category", humanize_field(input, "category"));
    json_object_set(out, "daypart", object_get_path(input, "daypart"));
    json_object_set(out, "day_type", object_get_path(input, "day_type"));
    json_object_set_new(out, "products", json_string(products_text));
    json_object_set_new(out, "commercial_source_text", json_string(comm));
    free(products_text);
    free(comm);
    json_decref(products);
    return out;
}

static json_t *prepare_simple_summary(json_t *input, const char *kind) {
    json_t *out = json_object();
    if (json_object_get(input, "category")) object_set_string_take(out, "category", humanize_field(input, "category"));
    if (json_object_get(input, "day_type")) json_object_set(out, "day_type", json_object_get(input, "day_type"));
    if (strcmp(kind, "category_daily") == 0 || strcmp(kind, "basket_daily") == 0) {
        json_t *arr = object_get_path(input, "daypart_summaries");
        char *text = render_readable(arr, 0);
        json_object_set_new(out, "daypart_summaries_oldest_to_newest", json_string(text));
        free(text);
    } else if (strcmp(kind, "category_monthly") == 0 || strcmp(kind, "basket_monthly") == 0) {
        json_t *arr = object_get_path(input, "daily_summaries");
        char *text = render_readable(arr, 0);
        json_object_set_new(out, "daily_summaries_oldest_to_newest", json_string(text));
        free(text);
    } else if (strcmp(kind, "category_profile") == 0 || strcmp(kind, "basket_profile") == 0) {
        const char *prefix = strcmp(kind, "category_profile") == 0 ? "" : "";
        (void)prefix;
        char *a = render_readable(object_get_path(input, "recent_daypart_summaries"), 0);
        char *b = render_readable(object_get_path(input, "recent_daily_summaries"), 0);
        char *c = render_readable(object_get_path(input, "monthly_summaries"), 0);
        json_object_set_new(out, "recent_daypart_summaries_oldest_to_newest", json_string(a));
        json_object_set_new(out, "recent_daily_summaries_oldest_to_newest", json_string(b));
        json_object_set_new(out, "monthly_summaries_oldest_to_newest", json_string(c));
        free(a);
        free(b);
        free(c);
    }
    return out;
}

static json_t *prepare_basket_daypart(json_t *input) {
    json_t *out = json_object();
    json_object_set(out, "daypart", object_get_path(input, "daypart"));
    json_object_set(out, "day_type", object_get_path(input, "day_type"));
    char *orders = render_readable(object_get_path(input, "orders"), 0);
    json_object_set_new(out, "complete_orders", json_string(orders));
    free(orders);
    return out;
}

static json_t *load_jump_graph(const AppConfig *cfg) {
    json_error_t err;
    return json_load_file(cfg->category_jumps_file, 0, &err);
}

static int str_in_array_casefold(json_t *arr, const char *value) {
    if (!json_is_array(arr)) return 0;
    char *v = lower_copy(value);
    size_t i;
    json_t *item;
    json_array_foreach(arr, i, item) {
        if (!json_is_string(item)) continue;
        char *s = lower_copy(json_string_value(item));
        int eq = strcmp(s, v) == 0;
        free(s);
        if (eq) {
            free(v);
            return 1;
        }
    }
    free(v);
    return 0;
}

static json_t *jump_prompt_dict(json_t *route, json_t *target) {
    json_t *row = json_object();
    json_object_set(row, "route_id", json_object_get(route, "route_id"));
    json_object_set(row, "source_categories", json_object_get(route, "source_categories"));
    json_object_set(row, "target_category", json_object_get(target, "category"));
    json_object_set(row, "intent", json_object_get(target, "intent"));
    json_object_set(row, "required_product_query_terms", json_object_get(target, "required_query_terms"));
    json_object_set(row, "allowed_source_terms", json_object_get(target, "allowed_source_terms"));
    return row;
}

static json_t *select_category_jumps(json_t *graph, json_t *summaries) {
    int limit = (int)json_integer_value(json_object_get(graph, "max_routes_per_profile"));
    if (limit < 1) limit = 5;
    json_t *eligible = json_array();
    json_t *routes = json_object_get(graph, "routes");
    size_t ri;
    json_t *route;
    json_array_foreach(routes, ri, route) {
        json_t *sources = json_object_get(route, "source_categories");
        int has_all = 1;
        size_t si;
        json_t *source;
        json_array_foreach(sources, si, source) {
            if (!json_is_string(source) || !json_object_get(summaries, json_string_value(source))) has_all = 0;
        }
        if (!has_all) continue;
        int priority = (int)json_integer_value(json_object_get(route, "priority"));
        json_t *targets = json_object_get(route, "targets");
        size_t ti;
        json_t *target;
        json_array_foreach(targets, ti, target) {
            const char *target_category = json_string_or_empty(target, "category");
            if (!*target_category || json_object_get(summaries, target_category)) continue;
            json_t *row = jump_prompt_dict(route, target);
            json_object_set_new(row, "_source_count", json_integer((json_int_t)json_array_size(sources)));
            json_object_set_new(row, "_target_order", json_integer((json_int_t)ti));
            json_object_set_new(row, "_priority", json_integer(priority));
            json_object_set_new(row, "_route_order", json_integer((json_int_t)ri));
            json_array_append_new(eligible, row);
        }
    }
    size_t n = json_array_size(eligible);
    for (size_t a = 0; a < n; a++) {
        for (size_t b = a + 1; b < n; b++) {
            json_t *ra = json_array_get(eligible, a);
            json_t *rb = json_array_get(eligible, b);
            long ka[] = {
                -json_integer_value(json_object_get(ra, "_source_count")),
                json_integer_value(json_object_get(ra, "_target_order")),
                -json_integer_value(json_object_get(ra, "_priority")),
                json_integer_value(json_object_get(ra, "_route_order")),
            };
            long kb[] = {
                -json_integer_value(json_object_get(rb, "_source_count")),
                json_integer_value(json_object_get(rb, "_target_order")),
                -json_integer_value(json_object_get(rb, "_priority")),
                json_integer_value(json_object_get(rb, "_route_order")),
            };
            int swap = 0;
            for (int k = 0; k < 4; k++) {
                if (kb[k] < ka[k]) {
                    swap = 1;
                    break;
                }
                if (kb[k] > ka[k]) break;
            }
            if (swap) {
                json_incref(ra);
                json_incref(rb);
                json_array_set_new(eligible, a, rb);
                json_array_set_new(eligible, b, ra);
            }
        }
    }
    json_t *selected = json_array();
    json_t *seen = json_array();
    for (size_t i = 0; i < json_array_size(eligible) && (int)json_array_size(selected) < limit; i++) {
        json_t *row = json_array_get(eligible, i);
        const char *target = json_string_or_empty(row, "target_category");
        if (str_in_array_casefold(seen, target)) continue;
        json_t *copy = json_deep_copy(row);
        json_object_del(copy, "_source_count");
        json_object_del(copy, "_target_order");
        json_object_del(copy, "_priority");
        json_object_del(copy, "_route_order");
        json_array_append_new(selected, copy);
        json_array_append_new(seen, json_string(target));
    }
    json_decref(seen);
    json_decref(eligible);
    return selected;
}

static json_t *prepare_exploratory(json_t *input, const AppConfig *cfg) {
    json_t *graph = load_jump_graph(cfg);
    json_t *summaries = json_object();
    json_t *raw = object_get_path(input, "category_summaries");
    const char *key;
    json_t *value;
    json_object_foreach(raw, key, value) {
        if (!key || !*key || !json_is_string(value) || !json_string_value(value)[0]) continue;
        char *clean = clean_text(json_string_value(value));
        json_object_set_new(summaries, key, json_string(clean));
        free(clean);
    }
    json_t *out = json_object();
    json_object_set_new(out, "category_summaries", summaries);
    json_object_set(out, "category_jump_graph_version", json_object_get(graph, "version"));
    json_object_set_new(out, "approved_category_jumps", select_category_jumps(graph, summaries));
    json_decref(graph);
    return out;
}

static json_t *prepare_feed_global_profile(json_t *input, const AppConfig *cfg, int location) {
    json_t *categories = json_array();
    json_t *profiles = object_get_path(input, "category_profiles");
    size_t i;
    json_t *profile;
    json_array_foreach(profiles, i, profile) {
        json_t *row = json_object();
        object_set_string_take(row, "category", humanize_field(profile, "category"));
        object_set_string_take(row, "summary_text", clean_json_text(profile, "summary_text"));
        json_array_append_new(categories, row);
    }
    char *cat_text = render_readable(categories, 0);
    json_t *graph = load_jump_graph(cfg);
    json_t *summary_map = json_object();
    json_array_foreach(categories, i, profile) {
        json_object_set(summary_map, json_string_or_empty(profile, "category"), json_object_get(profile, "summary_text"));
    }
    json_t *expansions = select_category_jumps(graph, summary_map);
    json_decref(summary_map);
    json_decref(graph);
    json_t *out = json_object();
    json_object_set_new(out, "category_profiles", json_string(cat_text));
    if (!location) object_set_string_take(out, "basket_summary_text", clean_json_text(input, "basket_summary_text"));
    json_object_set_new(out, "approved_category_expansions", expansions);
    free(cat_text);
    json_decref(categories);
    return out;
}

static json_t *prepare_mission_semantic(json_t *input) {
    json_t *products = object_get_path(input, "representative_products");
    StrBuf block = {0};
    size_t i;
    json_t *p;
    json_array_foreach(products, i, p) {
        char *category = humanize_field(p, "category");
        char *uses = clean_json_text(p, "general_product_uses");
        if (block.len) sb_append(&block, "\n");
        sb_appendf(&block, "- product: %s\n  category: %s", json_string_or_empty(p, "product_name"), category);
        if (*uses) sb_appendf(&block, "\n  general product uses, not user intent: %s", uses);
        free(category);
        free(uses);
    }
    json_t *out = json_object();
    object_set_string_take(out, "mission_name", clean_json_text(input, "mission_name"));
    object_set_string_take(out, "current_description", clean_json_text(input, "current_description"));
    object_set_string_take(out, "mission_class", clean_json_text(input, "mission_class"));
    object_set_string_take(out, "family", clean_json_text(input, "family"));
    char *dayparts = join_json_values(object_get_path(input, "dayparts"), ", ", "anytime");
    char *seasons = join_json_values(object_get_path(input, "seasons"), ", ", "all season");
    char *diet = join_json_values(object_get_path(input, "diet_tags"), ", ", "(none)");
    char *life = join_json_values(object_get_path(input, "lifestyle_tags"), ", ", "(none)");
    json_object_set_new(out, "dayparts", json_string(dayparts));
    json_object_set_new(out, "seasons", json_string(seasons));
    json_object_set_new(out, "diet_tags", json_string(diet));
    json_object_set_new(out, "lifestyle_tags", json_string(life));
    json_object_set_new(out, "representative_products", json_string(block.data ? block.data : "(none supplied)"));
    free(dayparts);
    free(seasons);
    free(diet);
    free(life);
    free(block.data);
    return out;
}

static json_t *prepare_running_update(json_t *input, const char *kind) {
    json_t *out = json_object();
    if (json_object_get(input, "category")) object_set_string_take(out, "category", humanize_field(input, "category"));
    char *new_order = render_readable(object_get_path(input, "new_order"), 0);
    char *recent = render_readable(object_get_path(input, "recent_orders"), 0);
    json_object_set_new(out, "new_order", json_string(new_order));
    json_object_set_new(out, "recent_orders", json_string(recent));
    free(new_order);
    free(recent);
    if (strcmp(kind, "category") == 0) {
        json_t *profile = project_running_category_profile(object_get_path(input, "previous_category_profile"));
        char *prev = render_readable(profile, 0);
        json_decref(profile);
        json_object_set_new(out, "previous_category_profile", json_string(*prev ? prev : "(none supplied - this is this category's first order)"));
        free(prev);
    } else if (strcmp(kind, "basket") == 0) {
        char *pairs = render_readable(object_get_path(input, "category_pair_evidence"), 0);
        json_t *profile = project_running_basket_profile(object_get_path(input, "previous_basket_profile"));
        char *prev = render_readable(profile, 0);
        json_decref(profile);
        json_object_set_new(out, "category_pair_evidence", json_string(pairs));
        json_object_set_new(out, "previous_basket_profile", json_string(*prev ? prev : "(none supplied - this is this user's first order)"));
        free(pairs);
        free(prev);
    }
    return out;
}

static json_t *prepare_running_global(json_t *input) {
    json_t *out = json_object();
    json_t *source_categories = object_get_path(input, "category_profiles");
    json_t *categories = json_array();
    size_t i;
    json_t *profile;
    json_array_foreach(source_categories, i, profile) {
        json_array_append_new(categories, project_running_global_category(profile));
    }
    json_t *basket_profile = project_running_global_basket(object_get_path(input, "basket_profile"));
    json_t *previous_profile = object_get_path(input, "previous_profile");
    static const char *const previous_fields[] = {
        "summary_text", "daypart_understanding", "basket_understanding", "shopping_style",
        "change_since_last_text", "uncertainty_text", NULL
    };
    json_t *previous_projection = project_object_fields(previous_profile, previous_fields);
    char *cats = render_readable(categories, 0);
    char *basket = render_readable(basket_profile, 0);
    char *prev = render_readable(previous_projection, 0);
    json_object_set_new(out, "category_profiles", json_string(cats));
    json_object_set_new(out, "basket_profile", json_string(basket));
    json_object_set_new(out, "previous_profile", json_string(*prev ? prev : "(none supplied - this is this user's first order)"));
    json_decref(categories);
    json_decref(basket_profile);
    json_decref(previous_projection);
    free(cats);
    free(basket);
    free(prev);
    return out;
}

static json_t *prepare_feed_quality_review(json_t *input) {
    json_t *out = json_object();
    json_object_set(out, "daypart", object_get_path(input, "daypart"));
    char *global = render_readable(object_get_path(input, "global_profile"), 0);
    char *categories = render_readable(object_get_path(input, "category_profiles"), 0);
    char *basket = render_readable(object_get_path(input, "basket_profile"), 0);
    char *recent = render_clean_bullet_list(object_get_path(input, "recent_summaries"));
    char *missions = render_clean_bullet_list(object_get_path(input, "eligible_mission_names"));
    char *selected_missions = render_readable(object_get_path(input, "selected_missions"), 0);
    char *selected_products = render_readable(object_get_path(input, "selected_products"), 0);
    json_object_set_new(out, "global_profile", json_string(global));
    json_object_set_new(out, "category_profiles", json_string(categories));
    json_object_set_new(out, "basket_profile", json_string(basket));
    json_object_set_new(out, "recent_summaries", json_string(recent));
    json_object_set_new(out, "eligible_mission_names", json_string(missions));
    json_object_set_new(out, "selected_missions", json_string(selected_missions));
    json_object_set_new(out, "selected_products", json_string(selected_products));
    free(global);
    free(categories);
    free(basket);
    free(recent);
    free(missions);
    free(selected_missions);
    free(selected_products);
    return out;
}

static json_t *prepare_occasion_occurrence(json_t *input) {
    json_t *out = json_object();
    json_object_set(out, "occasion_type", object_get_path(input, "occasion_type"));
    json_object_set(out, "occasion_name", object_get_path(input, "occasion_name"));
    char *baskets = render_readable(object_get_path(input, "basket_summaries"), 0);
    char *baseline = clean_json_text(input, "ordinary_baseline_text");
    json_object_set_new(out, "occasion_basket_evidence", json_string(baskets));
    json_object_set_new(out, "ordinary_baseline_not_occasion", json_string(baseline));
    free(baskets);
    free(baseline);
    return out;
}

static json_t *prepare_occasion_profile(json_t *input) {
    json_t *out = json_object();
    json_object_set(out, "occasion_type", object_get_path(input, "occasion_type"));
    char *summaries = render_readable(object_get_path(input, "occurrence_summaries"), 0);
    json_object_set_new(out, "occurrence_summaries", json_string(summaries));
    free(summaries);
    return out;
}

static json_t *prepare_dimension_summary(json_t *input, const AppConfig *cfg, char **error) {
    json_error_t jerr;
    json_t *reference = json_load_file(cfg->dimension_reference_file, 0, &jerr);
    if (!json_is_object(reference)) {
        if (error) asprintf(error, "could not load dimension reference '%s': %s",
                            cfg->dimension_reference_file, jerr.text);
        json_decref(reference);
        return NULL;
    }

    json_t *dimensions = json_array();
    json_t *source = json_object_get(input, "dimensions");
    size_t i;
    json_t *item;
    json_array_foreach(source, i, item) {
        const char *name = json_string_value(json_object_get(item, "key"));
        json_t *values = json_object_get(item, "value");
        json_t *entry = json_object_get(reference, name);
        json_t *enriched = json_object();
        json_object_set_new(enriched, "dimension_name", json_string(name));
        if (values) json_object_set(enriched, "selected_values", values);
        else json_object_set_new(enriched, "selected_values", json_null());
        if (json_is_object(entry)) {
            json_t *description = json_object_get(entry, "description");
            if (json_is_string(description)) json_object_set(enriched, "dimension_description", description);
            json_t *explanations = json_object_get(entry, "value_explanations");
            json_t *selected_descriptions = json_object();
            size_t value_index;
            json_t *value;
            json_array_foreach(values, value_index, value) {
                const char *selected = json_string_value(value);
                json_t *explanation = selected && json_is_object(explanations)
                    ? json_object_get(explanations, selected) : NULL;
                if (json_is_string(explanation))
                    json_object_set(selected_descriptions, selected, explanation);
            }
            if (json_object_size(selected_descriptions) > 0)
                json_object_set_new(enriched, "selected_value_descriptions", selected_descriptions);
            else
                json_decref(selected_descriptions);
        }
        json_array_append_new(dimensions, enriched);
    }
    json_decref(reference);
    json_t *out = json_object();
    json_object_set_new(out, "dimensions", dimensions);
    return out;
}

static char *normalize_dimension_sentence(const char *input) {
    StrBuf out = {0};
    int pending_space = 0;
    for (const unsigned char *p = (const unsigned char *)(input ? input : ""); *p; p++) {
        if (isspace(*p)) {
            if (out.len) pending_space = 1;
            continue;
        }
        if (pending_space) sb_append(&out, " ");
        pending_space = 0;
        char byte[2] = {(char)*p, '\0'};
        sb_append(&out, byte);
    }
    return sb_take(&out);
}

static json_t *format_dimension_summary_output(json_t *result, json_t *prepared, char **error) {
    json_t *sentences = json_object_get(result, "sentences");
    size_t sentence_count = json_array_size(sentences);
    (void)prepared;
    if (sentence_count == 0) {
        if (error) *error = xstrdup("at least one sentence object is required");
        return NULL;
    }

    StrBuf summary = {0};
    for (size_t i = 0; i < sentence_count; i++) {
        json_t *sentence = json_array_get(sentences, i);
        const char *raw = json_string_value(json_object_get(sentence, "description"));
        if (!json_is_string(json_object_get(sentence, "description"))) {
            if (error) *error = xstrdup("each sentence requires a description");
            free(summary.data);
            return NULL;
        }
        char *description = normalize_dimension_sentence(raw);
        if (!*description) {
            if (error) asprintf(error, "sentence %zu is empty", i + 1);
            free(description);
            free(summary.data);
            return NULL;
        }
        if (summary.len) sb_append(&summary, " ");
        sb_append(&summary, description);
        size_t len = strlen(description);
        if (len == 0 || (description[len - 1] != '.' && description[len - 1] != '!' && description[len - 1] != '?'))
            sb_append(&summary, ".");
        free(description);
    }
    json_t *out = json_object();
    json_object_set_new(out, "summary", json_string(summary.data ? summary.data : ""));
    free(summary.data);
    return out;
}

json_t *prepare_input_for_task(const MinutesTaskDef *task, json_t *input, const AppConfig *cfg, char **error) {
    (void)error;
    json_t *working = json_deep_copy(input);
    if (strcmp(task->name, "query_improvement") == 0 || strcmp(task->name, "query_parse") == 0) {
        const char *query = json_string_or_empty(working, "query");
        if (*query) {
            char *indian = retrieve_keyword_context(cfg->indian_context_file, query);
            if (indian) {
                json_object_set_new(working, "indian_context", json_string(indian));
                free(indian);
            }
            char *brand = retrieve_keyword_context(cfg->brand_context_file, query);
            if (brand) {
                json_object_set_new(working, "brand_context", json_string(brand));
                free(brand);
            }
        }
    }
    if (!task->prepare || !*task->prepare) return working;

    json_t *out = NULL;
    if (strcmp(task->prepare, "prepare_dimension_summary") == 0) out = prepare_dimension_summary(working, cfg, error);
    else if (strcmp(task->prepare, "_prepare_product_knowledge") == 0) out = prepare_product_knowledge(working);
    else if (strcmp(task->prepare, "_prepare_mission_semantic_document") == 0) out = prepare_mission_semantic(working);
    else if (strcmp(task->prepare, "_prepare_feed_category_daypart") == 0) out = prepare_feed_category_daypart(working, 0);
    else if (strcmp(task->prepare, "_prepare_feed_location_category_daypart") == 0) out = prepare_feed_category_daypart(working, 1);
    else if (strcmp(task->prepare, "_prepare_feed_category_daily") == 0) out = prepare_simple_summary(working, "category_daily");
    else if (strcmp(task->prepare, "_prepare_feed_category_monthly") == 0) out = prepare_simple_summary(working, "category_monthly");
    else if (strcmp(task->prepare, "_prepare_feed_category_profile") == 0) out = prepare_simple_summary(working, "category_profile");
    else if (strcmp(task->prepare, "_prepare_feed_basket_daypart") == 0) out = prepare_basket_daypart(working);
    else if (strcmp(task->prepare, "_prepare_feed_basket_daily") == 0) out = prepare_simple_summary(working, "basket_daily");
    else if (strcmp(task->prepare, "_prepare_feed_basket_monthly") == 0) out = prepare_simple_summary(working, "basket_monthly");
    else if (strcmp(task->prepare, "_prepare_feed_basket_profile") == 0) out = prepare_simple_summary(working, "basket_profile");
    else if (strcmp(task->prepare, "_prepare_feed_global_profile") == 0) out = prepare_feed_global_profile(working, cfg, 0);
    else if (strcmp(task->prepare, "_prepare_feed_location_global_profile") == 0) out = prepare_feed_global_profile(working, cfg, 1);
    else if (strcmp(task->prepare, "prepare_exploratory_prompt") == 0) out = prepare_exploratory(working, cfg);
    else if (strcmp(task->prepare, "_prepare_running_category_profile_update") == 0) out = prepare_running_update(working, "category");
    else if (strcmp(task->prepare, "_prepare_running_basket_profile_update") == 0) out = prepare_running_update(working, "basket");
    else if (strcmp(task->prepare, "_prepare_running_profile_update") == 0) out = prepare_running_global(working);
    else if (strcmp(task->prepare, "_prepare_feed_quality_review") == 0) out = prepare_feed_quality_review(working);
    else if (strcmp(task->prepare, "_prepare_occasion_event_occurrence") == 0) out = prepare_occasion_occurrence(working);
    else if (strcmp(task->prepare, "_prepare_user_occasion_event_profile") == 0) out = prepare_occasion_profile(working);
    else {
        out = json_object();
        const char *key;
        json_t *value;
        json_object_foreach(working, key, value) {
            if (json_is_object(value) || json_is_array(value)) {
                char *rendered = render_readable(value, 0);
                json_object_set_new(out, key, json_string(rendered));
                free(rendered);
            } else {
                json_object_set(out, key, value);
            }
        }
    }
    json_decref(working);
    return out;
}

static char *lower_json_dump(json_t *v) {
    char *dump = json_dumps(v, JSON_COMPACT | JSON_ENCODE_ANY);
    char *lower = lower_copy(dump ? dump : "");
    free(dump);
    return lower;
}

static const char *field_value(json_t *obj, const char *key) {
    json_t *v = json_object_get(obj, key);
    return json_is_string(v) ? json_string_value(v) : NULL;
}

static int commercial_value_allowed(const char *field, const char *value) {
    if (!value) return 1;
    if (strcmp(value, "not_observed") == 0) return 1;
    if (strcmp(field, "brand_category") == 0) return strcmp(value, "national") == 0 || strcmp(value, "d2c") == 0 || strcmp(value, "cheap") == 0 || strcmp(value, "local") == 0;
    if (strcmp(field, "brand_tier") == 0) return strcmp(value, "value") == 0 || strcmp(value, "mass") == 0 || strcmp(value, "mass_premium") == 0 || strcmp(value, "premium") == 0;
    if (strcmp(field, "price_tier") == 0) return strcmp(value, "low") == 0 || strcmp(value, "mid") == 0 || strcmp(value, "high") == 0;
    return 0;
}

static int validate_commercial_summary(json_t *result, json_t *payload, char **error) {
    const char *summary = json_string_or_empty(result, "summary_text");
    char *lower_summary = lower_copy(summary);
    if (!strstr(lower_summary, "commercial preference:") ||
        !strstr(lower_summary, "brand_category=") ||
        !strstr(lower_summary, "brand_tier=") ||
        !strstr(lower_summary, "price_tier=")) {
        free(lower_summary);
        asprintf(error, "summary_text must include a Commercial preference clause with brand_category, brand_tier, and price_tier");
        return -1;
    }
    char *source = lower_json_dump(payload);
    const char *fields[] = {"brand_category", "brand_tier", "price_tier", NULL};
    for (int i = 0; fields[i]; i++) {
        char *needle = NULL;
        asprintf(&needle, "%s=", fields[i]);
        char *p = strstr(lower_summary, needle);
        free(needle);
        if (!p) continue;
        p = strchr(p, '=');
        p++;
        char value[64] = {0};
        size_t j = 0;
        while (*p && (isalnum((unsigned char)*p) || *p == '_') && j + 1 < sizeof(value)) value[j++] = *p++;
        if (!commercial_value_allowed(fields[i], value)) {
            asprintf(error, "%s=%s is not approved", fields[i], value);
            free(source);
            free(lower_summary);
            return -1;
        }
        if (strcmp(value, "not_observed") != 0) {
            char *evidence = NULL;
            asprintf(&evidence, "%s=%s", fields[i], value);
            int ok = strstr(source, evidence) != NULL;
            free(evidence);
            if (!ok) {
                asprintf(error, "%s=%s is not explicitly supplied by the preceding evidence", fields[i], value);
                free(source);
                free(lower_summary);
                return -1;
            }
        }
    }
    free(source);
    free(lower_summary);
    return 0;
}

static int validate_profile_queries(json_t *result, json_t *payload, char **error) {
    char *evidence = lower_json_dump(payload);
    json_t *brands = json_array();
    char *scan = evidence;
    while ((scan = strstr(scan, "brand:"))) {
        scan += strlen("brand:");
        while (*scan == ' ') scan++;
        char brand[128] = {0};
        size_t j = 0;
        while (*scan && *scan != '\\' && *scan != '\n' && *scan != ',' && j + 1 < sizeof(brand)) brand[j++] = *scan++;
        if (brand[0] && strcmp(brand, "none") != 0 && strcmp(brand, "null") != 0) json_array_append_new(brands, json_string(brand));
    }
    json_t *queries = json_array();
    json_t *mission = json_object_get(result, "mission_queries");
    size_t i;
    json_t *q;
    json_array_foreach(mission, i, q) if (json_is_string(q)) json_array_append(queries, q);
    json_t *profiles = json_object_get(result, "daypart_profiles");
    json_t *profile;
    json_array_foreach(profiles, i, profile) {
        json_t *mq = json_object_get(profile, "mission_queries");
        size_t k;
        json_t *v;
        json_array_foreach(mq, k, v) if (json_is_string(v)) json_array_append(queries, v);
    }
    json_array_foreach(queries, i, q) {
        char *ql = lower_copy(json_string_value(q));
        size_t b;
        json_t *brand;
        json_array_foreach(brands, b, brand) {
            if (strstr(ql, json_string_value(brand))) {
                asprintf(error, "mission queries must describe a need/use case rather than repeat a brand; received %s", json_string_value(q));
                free(ql);
                json_decref(queries);
                json_decref(brands);
                free(evidence);
                return -1;
            }
        }
        free(ql);
    }
    json_decref(queries);
    json_decref(brands);
    free(evidence);
    return 0;
}

static int validate_global(json_t *result, json_t *payload, char **error) {
    const char *category_text = json_string_or_empty(payload, "category_profiles");
    const char *basket_text = json_string_or_empty(payload, "basket_summary_text");
    char *evidence = NULL;
    asprintf(&evidence, "%s %s", category_text, basket_text);
    char *evidence_lower = lower_copy(evidence);
    const char *fields[] = {"brand_category", "brand_tier", "price_tier", NULL};
    for (int i = 0; fields[i]; i++) {
        const char *value = field_value(result, fields[i]);
        if (value && *value) {
            char *vl = lower_copy(value);
            int ok = strstr(evidence_lower, vl) != NULL;
            free(vl);
            if (!ok) {
                asprintf(error, "%s=%s is not explicitly supported by category-profile text; return null", fields[i], value);
                free(evidence);
                free(evidence_lower);
                return -1;
            }
        }
    }
    json_t *categories = json_array();
    char *lines = xstrdup(category_text);
    for (char *line = lines; line && *line;) {
        char *next = strchr(line, '\n');
        if (next) *next++ = '\0';
        while (isspace((unsigned char)*line)) line++;
        char *lower_line = lower_copy(line);
        if (strncmp(lower_line, "category:", 9) == 0) {
            char *category = line + 9;
            while (isspace((unsigned char)*category)) category++;
            char *end = category + strlen(category);
            while (end > category && isspace((unsigned char)end[-1])) *--end = '\0';
            if (*category) {
                char *normalized = lower_copy(category);
                json_array_append_new(categories, json_string(normalized));
                free(normalized);
            }
        }
        free(lower_line);
        line = next;
    }
    free(lines);
    const char *lanes[] = {"mission_queries", "product_queries"};
    const char *lane_labels[] = {"mission", "product"};
    for (int lane = 0; lane < 2; lane++) {
        json_t *queries = json_object_get(result, lanes[lane]);
        size_t qi;
        json_t *query;
        json_array_foreach(queries, qi, query) {
            if (!json_is_string(query)) continue;
            char *query_lower = lower_copy(json_string_value(query));
            size_t ci;
            json_t *category;
            json_array_foreach(categories, ci, category) {
                const char *cat = json_string_value(category);
                if (*cat && strstr(query_lower, cat)) {
                    asprintf(error, "global %s queries must expand beyond the observed category; received '%s'", lane_labels[lane], json_string_value(query));
                    free(query_lower);
                    json_decref(categories);
                    free(evidence);
                    free(evidence_lower);
                    return -1;
                }
            }
            free(query_lower);
        }
    }
    json_decref(categories);
    json_t *expansions = json_object_get(payload, "approved_category_expansions");
    json_t *mission = json_object_get(result, "mission_queries");
    json_t *product = json_object_get(result, "product_queries");
    char *mission_dump = lower_json_dump(mission);
    char *product_dump = lower_json_dump(product);
    size_t i;
    json_t *exp;
    json_array_foreach(expansions, i, exp) {
        json_t *terms = json_object_get(exp, "required_product_query_terms");
        int product_ok = 0;
        int mission_ok = 0;
        size_t j;
        json_t *term;
        json_array_foreach(terms, j, term) {
            if (!json_is_string(term)) continue;
            char *tl = lower_copy(json_string_value(term));
            product_ok = product_ok || strstr(product_dump, tl) != NULL;
            mission_ok = mission_ok || strstr(mission_dump, tl) != NULL;
            free(tl);
        }
        if (!product_ok || !mission_ok) {
            char *terms_dump = json_dumps(terms, JSON_COMPACT | JSON_ENCODE_ANY);
            if (!product_ok) {
                asprintf(error,
                         "global product queries must cover every approved category expansion; missing one of %s",
                         terms_dump ? terms_dump : "[]");
            } else {
                asprintf(error,
                         "global mission queries must cover every approved category expansion; missing one of %s",
                         terms_dump ? terms_dump : "[]");
            }
            free(terms_dump);
            free(mission_dump);
            free(product_dump);
            free(evidence);
            free(evidence_lower);
            return -1;
        }
    }
    free(mission_dump);
    free(product_dump);
    free(evidence);
    free(evidence_lower);
    return 0;
}

static int query_array_covers_terms(json_t *queries, json_t *terms) {
    char *query_text = lower_json_dump(queries);
    int covered = 0;
    size_t i;
    json_t *term;
    json_array_foreach(terms, i, term) {
        if (!json_is_string(term)) continue;
        char *needle = lower_copy(json_string_value(term));
        covered = strstr(query_text, needle) != NULL;
        free(needle);
        if (covered) break;
    }
    free(query_text);
    return covered;
}

static void complete_location_global_expansions(json_t *result, json_t *payload) {
    json_t *mission = json_object_get(result, "mission_queries");
    json_t *product = json_object_get(result, "product_queries");
    json_t *expansions = json_object_get(payload, "approved_category_expansions");
    size_t i;
    json_t *expansion;
    json_array_foreach(expansions, i, expansion) {
        json_t *terms = json_object_get(expansion, "required_product_query_terms");
        const char *term = NULL;
        size_t j;
        json_t *item;
        json_array_foreach(terms, j, item) {
            if (json_is_string(item) && *json_string_value(item)) {
                term = json_string_value(item);
                break;
            }
        }
        if (!term) continue;
        if (!query_array_covers_terms(mission, terms)) {
            char *query = NULL;
            if (asprintf(&query, "%s routine", term) >= 0)
                json_array_append_new(mission, json_string(query));
            free(query);
        }
        if (!query_array_covers_terms(product, terms))
            json_array_append_new(product, json_string(term));
    }
}

static int word_in_text(const char *text, const char *term) {
    char *tl = lower_copy(text);
    char *trm = lower_copy(term);
    int ok = strstr(tl, trm) != NULL;
    free(tl);
    free(trm);
    return ok;
}

static int validate_exploratory(json_t *result, json_t *payload, char **error) {
    json_t *approved = json_object_get(payload, "approved_category_jumps");
    json_t *rows = json_object_get(result, "exploratory_routes");
    size_t approved_n = json_is_array(approved) ? json_array_size(approved) : 0;
    size_t row_n = json_is_array(rows) ? json_array_size(rows) : 0;
    if (approved_n == 0) {
        if (row_n != 0) {
            asprintf(error, "no category jumps were approved, so exploratory_routes must be empty");
            return -1;
        }
        return 0;
    }
    if (row_n != approved_n) {
        asprintf(error, "expected exactly %zu approved exploratory routes, got %zu", approved_n, row_n);
        return -1;
    }
    size_t i;
    json_t *row;
    json_t *seen = json_array();
    json_array_foreach(rows, i, row) {
        const char *route_id = json_string_or_empty(row, "route_id");
        const char *target = json_string_or_empty(row, "target_category");
        json_t *matched = NULL;
        size_t j;
        json_t *ap;
        json_array_foreach(approved, j, ap) {
            if (strcmp(route_id, json_string_or_empty(ap, "route_id")) == 0 &&
                strcmp(target, json_string_or_empty(ap, "target_category")) == 0) {
                matched = ap;
                break;
            }
        }
        if (!matched) {
            asprintf(error, "unapproved exploratory route: %s/%s", route_id, target);
            json_decref(seen);
            return -1;
        }
        char *route_key = NULL;
        asprintf(&route_key, "%s/%s", route_id, target);
        if (str_in_array_casefold(seen, route_key)) {
            asprintf(error, "duplicate exploratory route: %s/%s", route_id, target);
            free(route_key);
            json_decref(seen);
            return -1;
        }
        json_array_append_new(seen, json_string(route_key));
        free(route_key);
        json_t *expected_sources = json_object_get(matched, "source_categories");
        json_t *actual_sources = json_object_get(row, "source_categories");
        int sources_match = json_array_size(expected_sources) == json_array_size(actual_sources);
        for (size_t si = 0; sources_match && si < json_array_size(expected_sources); si++) {
            json_t *expected = json_array_get(expected_sources, si);
            json_t *actual = json_array_get(actual_sources, si);
            sources_match = json_is_string(expected) && json_is_string(actual) &&
                            strcmp(json_string_value(expected), json_string_value(actual)) == 0;
        }
        if (!sources_match) {
            asprintf(error, "route %s/%s must preserve approved source_categories", route_id, target);
            json_decref(seen);
            return -1;
        }
        char *product_queries = lower_json_dump(json_object_get(row, "product_queries"));
        json_t *terms = json_object_get(matched, "required_product_query_terms");
        int has_term = 0;
        json_t *term;
        json_array_foreach(terms, j, term) {
            if (json_is_string(term) && word_in_text(product_queries, json_string_value(term))) has_term = 1;
        }
        if (!has_term) {
            asprintf(error, "route %s/%s product_queries do not name the approved target product space", route_id, target);
            free(product_queries);
            json_decref(seen);
            return -1;
        }
        json_t *allowed = json_object_get(matched, "allowed_source_terms");
        json_t *sources = json_object_get(matched, "source_categories");
        for (size_t si = 0; si < json_array_size(sources); si++) {
            json_t *source = json_array_get(sources, si);
            const char *source_text = json_is_string(source) ? json_string_value(source) : "";
            StrBuf normalized_source = {0};
            for (size_t ci = 0; source_text[ci]; ci++) {
                char c = source_text[ci];
                char prev = ci ? source_text[ci - 1] : '\0';
                if (isupper((unsigned char)c) && islower((unsigned char)prev)) sb_append(&normalized_source, " ");
                char lower = (char)tolower((unsigned char)c);
                sb_appendf(&normalized_source, "%c", lower);
            }
            StrBuf token = {0};
            for (const char *p = normalized_source.data ? normalized_source.data : ""; ; p++) {
                char c = *p;
                if (isalnum((unsigned char)c)) {
                    sb_appendf(&token, "%c", c);
                }
                else if (token.len) {
                    if (token.len > 3) {
                        char *word = sb_take(&token);
                        int permitted = str_in_array_casefold(allowed, word);
                        if (!permitted && contains_word(product_queries, word)) {
                            asprintf(error, "route %s/%s product_queries repeat source-category term '%s'", route_id, target, word);
                            free(word);
                            free(product_queries);
                            json_decref(seen);
                            return -1;
                        }
                        if (!permitted && strlen(word) > 4 && word[strlen(word) - 1] == 's') {
                            word[strlen(word) - 1] = '\0';
                            if (contains_word(product_queries, word)) {
                                asprintf(error, "route %s/%s product_queries repeat source-category term '%s'", route_id, target, word);
                                free(word);
                                free(product_queries);
                                json_decref(seen);
                                return -1;
                            }
                        }
                        free(word);
                    }
                    token.len = 0;
                    free(token.data);
                    token.data = NULL;
                }
                if (!c) break;
            }
            free(token.data);
            free(normalized_source.data);
        }
        free(product_queries);
    }
    json_decref(seen);
    return 0;
}

json_t *post_process_result(const MinutesTaskDef *task, json_t *result, json_t *prepared,
                            const AppConfig *cfg, char **error) {
    (void)cfg;
    if (!task->postprocess || !*task->postprocess) return json_deep_copy(result);
    if (strcmp(task->postprocess, "format_dimension_summary_output") == 0) {
        return format_dimension_summary_output(result, prepared, error);
    } else if (strcmp(task->postprocess, "validate_feed_category_commercial_output") == 0) {
        if (validate_commercial_summary(result, prepared, error) != 0) return NULL;
    } else if (strcmp(task->postprocess, "validate_feed_category_profile_output") == 0) {
        if (validate_commercial_summary(result, prepared, error) != 0) return NULL;
        if (validate_profile_queries(result, prepared, error) != 0) return NULL;
    } else if (strcmp(task->postprocess, "validate_feed_profile_query_output") == 0) {
        if (validate_profile_queries(result, prepared, error) != 0) return NULL;
    } else if (strcmp(task->postprocess, "validate_feed_global_profile_output") == 0) {
        if (strcmp(task->name, "location_global_profile") == 0)
            complete_location_global_expansions(result, prepared);
        if (validate_global(result, prepared, error) != 0) return NULL;
    } else if (strcmp(task->postprocess, "validate_exploratory_output") == 0) {
        if (validate_exploratory(result, prepared, error) != 0) return NULL;
    }
    return json_deep_copy(result);
}

json_t *apply_response_transform(const MinutesTaskDef *task, json_t *result) {
    json_t *out = json_deep_copy(result);
    if (task->drop_fields_csv && *task->drop_fields_csv) {
        char *copy = xstrdup(task->drop_fields_csv);
        for (char *tok = strtok(copy, ","); tok; tok = strtok(NULL, ",")) {
            while (isspace((unsigned char)*tok)) tok++;
            if (*tok) json_object_del(out, tok);
        }
        free(copy);
    }
    return out;
}
