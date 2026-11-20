#include "json_schema.h"

#include <ctype.h>
#include <stdio.h>
#include <string.h>

static int validate_inner(json_t *root, json_t *schema, json_t *value, char *err, size_t err_len);

json_t *schema_resolve_ref(json_t *root_schema, const char *ref) {
    if (!root_schema || !ref || strncmp(ref, "#/$defs/", 8) != 0) {
        return NULL;
    }
    return json_object_get(json_object_get(root_schema, "$defs"), ref + 8);
}

static const char *schema_type(json_t *schema) {
    json_t *type = json_object_get(schema, "type");
    return json_is_string(type) ? json_string_value(type) : NULL;
}

static int validate_any_of(json_t *root, json_t *schema, json_t *value, char *err, size_t err_len) {
    json_t *any_of = json_object_get(schema, "anyOf");
    if (!json_is_array(any_of)) {
        return 0;
    }
    size_t i;
    json_t *candidate;
    char local[256];
    json_array_foreach(any_of, i, candidate) {
        local[0] = '\0';
        if (validate_inner(root, candidate, value, local, sizeof(local)) == 0) {
            return 0;
        }
    }
    snprintf(err, err_len, "value did not match any allowed schema");
    return -1;
}

static int type_matches(const char *type, json_t *value) {
    if (!type) return 1;
    if (strcmp(type, "object") == 0) return json_is_object(value);
    if (strcmp(type, "array") == 0) return json_is_array(value);
    if (strcmp(type, "string") == 0) return json_is_string(value);
    if (strcmp(type, "integer") == 0) return json_is_integer(value);
    if (strcmp(type, "number") == 0) return json_is_number(value);
    if (strcmp(type, "boolean") == 0) return json_is_boolean(value);
    if (strcmp(type, "null") == 0) return json_is_null(value);
    return 1;
}

static int validate_enum(json_t *schema, json_t *value, char *err, size_t err_len) {
    json_t *items = json_object_get(schema, "enum");
    if (!json_is_array(items)) return 0;
    size_t i;
    json_t *item;
    json_array_foreach(items, i, item) {
        if (json_equal(item, value)) return 0;
    }
    snprintf(err, err_len, "value is not in enum");
    return -1;
}

static int validate_const(json_t *schema, json_t *value, char *err, size_t err_len) {
    json_t *expected = json_object_get(schema, "const");
    if (!expected) return 0;
    if (json_equal(expected, value)) return 0;
    snprintf(err, err_len, "value does not match const");
    return -1;
}

static int object_has_key(json_t *obj, const char *key) {
    return json_object_get(obj, key) != NULL;
}

static int validate_object(json_t *root, json_t *schema, json_t *value, char *err, size_t err_len) {
    json_t *required = json_object_get(schema, "required");
    if (json_is_array(required)) {
        size_t i;
        json_t *name;
        json_array_foreach(required, i, name) {
            const char *key = json_string_value(name);
            if (key && !object_has_key(value, key)) {
                snprintf(err, err_len, "missing required field '%s'", key);
                return -1;
            }
        }
    }

    json_t *properties = json_object_get(schema, "properties");
    if (json_is_object(properties)) {
        const char *key;
        json_t *child_schema;
        json_object_foreach(properties, key, child_schema) {
            json_t *child = json_object_get(value, key);
            if (child && validate_inner(root, child_schema, child, err, err_len) != 0) {
                char nested[512];
                snprintf(nested, sizeof(nested), "%s: %s", key, err);
                snprintf(err, err_len, "%s", nested);
                return -1;
            }
        }
    }

    json_t *additional = json_object_get(schema, "additionalProperties");
    if (json_is_false(additional) && json_is_object(properties)) {
        const char *key;
        json_t *child;
        json_object_foreach(value, key, child) {
            (void)child;
            if (!json_object_get(properties, key)) {
                snprintf(err, err_len, "extra field '%s' is not permitted", key);
                return -1;
            }
        }
    }
    return 0;
}

static int validate_array(json_t *root, json_t *schema, json_t *value, char *err, size_t err_len) {
    json_t *min_items = json_object_get(schema, "minItems");
    json_t *max_items = json_object_get(schema, "maxItems");
    size_t size = json_array_size(value);
    if (json_is_integer(min_items) && size < (size_t)json_integer_value(min_items)) {
        snprintf(err, err_len, "array has too few items");
        return -1;
    }
    if (json_is_integer(max_items) && size > (size_t)json_integer_value(max_items)) {
        snprintf(err, err_len, "array has too many items");
        return -1;
    }
    json_t *items = json_object_get(schema, "items");
    if (items) {
        size_t i;
        json_t *child;
        json_array_foreach(value, i, child) {
            if (validate_inner(root, items, child, err, err_len) != 0) {
                char nested[512];
                snprintf(nested, sizeof(nested), "[%zu]: %s", i, err);
                snprintf(err, err_len, "%s", nested);
                return -1;
            }
        }
    }
    return 0;
}

static int validate_scalar(json_t *schema, json_t *value, char *err, size_t err_len) {
    json_t *min_len = json_object_get(schema, "minLength");
    if (json_is_string(value) && json_is_integer(min_len) &&
        strlen(json_string_value(value)) < (size_t)json_integer_value(min_len)) {
        snprintf(err, err_len, "string is shorter than minLength");
        return -1;
    }
    json_t *max_len = json_object_get(schema, "maxLength");
    if (json_is_string(value) && json_is_integer(max_len) &&
        strlen(json_string_value(value)) > (size_t)json_integer_value(max_len)) {
        snprintf(err, err_len, "string is longer than maxLength");
        return -1;
    }
    json_t *minimum = json_object_get(schema, "minimum");
    if (json_is_number(value) && json_is_number(minimum) && json_number_value(value) < json_number_value(minimum)) {
        snprintf(err, err_len, "number is below minimum");
        return -1;
    }
    json_t *maximum = json_object_get(schema, "maximum");
    if (json_is_number(value) && json_is_number(maximum) && json_number_value(value) > json_number_value(maximum)) {
        snprintf(err, err_len, "number is above maximum");
        return -1;
    }
    json_t *format = json_object_get(schema, "format");
    if (json_is_string(value) && json_is_string(format) &&
        strcmp(json_string_value(format), "date-time") == 0) {
        const char *s = json_string_value(value);
        size_t len = strlen(s);
        if (len < 19 || !isdigit((unsigned char)s[0]) || !isdigit((unsigned char)s[1]) ||
            !isdigit((unsigned char)s[2]) || !isdigit((unsigned char)s[3]) ||
            s[4] != '-' || s[7] != '-' || s[10] != 'T' || s[13] != ':' || s[16] != ':') {
            snprintf(err, err_len, "string is not a valid date-time");
            return -1;
        }
    }
    return 0;
}

static int validate_inner(json_t *root, json_t *schema, json_t *value, char *err, size_t err_len) {
    json_t *ref = json_object_get(schema, "$ref");
    if (json_is_string(ref)) {
        json_t *resolved = schema_resolve_ref(root, json_string_value(ref));
        if (!resolved) {
            snprintf(err, err_len, "unresolved schema ref");
            return -1;
        }
        return validate_inner(root, resolved, value, err, err_len);
    }
    if (json_object_get(schema, "anyOf")) {
        return validate_any_of(root, schema, value, err, err_len);
    }
    if (validate_const(schema, value, err, err_len) != 0) {
        return -1;
    }
    if (validate_enum(schema, value, err, err_len) != 0) {
        return -1;
    }
    const char *type = schema_type(schema);
    if (!type_matches(type, value)) {
        snprintf(err, err_len, "expected type %s", type ? type : "unknown");
        return -1;
    }
    if (json_is_object(value)) return validate_object(root, schema, value, err, err_len);
    if (json_is_array(value)) return validate_array(root, schema, value, err, err_len);
    return validate_scalar(schema, value, err, err_len);
}

int schema_validate(json_t *root_schema, json_t *schema, json_t *value, char *err, size_t err_len) {
    if (!root_schema || !schema || !value) {
        snprintf(err, err_len, "schema or value is null");
        return -1;
    }
    err[0] = '\0';
    return validate_inner(root_schema, schema, value, err, err_len);
}

static void apply_defaults_inner(json_t *root, json_t *schema, json_t *value) {
    json_t *ref = json_object_get(schema, "$ref");
    if (json_is_string(ref)) {
        json_t *resolved = schema_resolve_ref(root, json_string_value(ref));
        if (resolved) apply_defaults_inner(root, resolved, value);
        return;
    }
    json_t *any_of = json_object_get(schema, "anyOf");
    if (json_is_array(any_of)) {
        size_t i;
        json_t *candidate;
        json_array_foreach(any_of, i, candidate) {
            apply_defaults_inner(root, candidate, value);
        }
        return;
    }
    if (json_is_array(value)) {
        json_t *items = json_object_get(schema, "items");
        if (items) {
            size_t i;
            json_t *child;
            json_array_foreach(value, i, child) {
                apply_defaults_inner(root, items, child);
            }
        }
        return;
    }
    if (!json_is_object(value)) return;
    json_t *properties = json_object_get(schema, "properties");
    if (!json_is_object(properties)) return;

    const char *key;
    json_t *child_schema;
    json_object_foreach(properties, key, child_schema) {
        json_t *child = json_object_get(value, key);
        if (!child) {
            json_t *def = json_object_get(child_schema, "default");
            if (def) json_object_set(value, key, def);
            continue;
        }
        apply_defaults_inner(root, child_schema, child);
    }
}

int schema_apply_defaults(json_t *root_schema, json_t *schema, json_t *value) {
    if (!root_schema || !schema || !value) return -1;
    apply_defaults_inner(root_schema, schema, value);
    return 0;
}

static void prune_extra_inner(json_t *root, json_t *schema, json_t *value) {
    json_t *ref = json_object_get(schema, "$ref");
    if (json_is_string(ref)) {
        json_t *resolved = schema_resolve_ref(root, json_string_value(ref));
        if (resolved) prune_extra_inner(root, resolved, value);
        return;
    }

    json_t *any_of = json_object_get(schema, "anyOf");
    if (json_is_array(any_of)) {
        size_t i;
        json_t *candidate;
        json_array_foreach(any_of, i, candidate) {
            if (!json_object_get(candidate, "type") && !json_object_get(candidate, "$ref") &&
                !json_object_get(candidate, "properties") && !json_object_get(candidate, "items")) {
                continue;
            }
            char ignored[256];
            if (validate_inner(root, candidate, value, ignored, sizeof(ignored)) == 0 ||
                type_matches(schema_type(candidate), value) ||
                json_object_get(candidate, "$ref")) {
                prune_extra_inner(root, candidate, value);
            }
        }
        return;
    }

    if (json_is_array(value)) {
        json_t *items = json_object_get(schema, "items");
        if (items) {
            size_t i;
            json_t *child;
            json_array_foreach(value, i, child) {
                prune_extra_inner(root, items, child);
            }
        }
        return;
    }

    if (!json_is_object(value)) return;
    json_t *properties = json_object_get(schema, "properties");
    if (!json_is_object(properties)) return;

    json_t *to_delete = json_array();
    const char *key;
    json_t *child;
    json_object_foreach(value, key, child) {
        if (!json_object_get(properties, key)) {
            json_array_append_new(to_delete, json_string(key));
        }
    }
    size_t i;
    json_t *name;
    json_array_foreach(to_delete, i, name) {
        json_object_del(value, json_string_value(name));
    }
    json_decref(to_delete);

    json_t *child_schema;
    json_object_foreach(properties, key, child_schema) {
        child = json_object_get(value, key);
        if (child) prune_extra_inner(root, child_schema, child);
    }
}

int schema_prune_extra(json_t *root_schema, json_t *schema, json_t *value) {
    if (!root_schema || !schema || !value) return -1;
    prune_extra_inner(root_schema, schema, value);
    return 0;
}
