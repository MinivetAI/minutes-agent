#ifndef FOOD_AGENT_JSON_SCHEMA_H
#define FOOD_AGENT_JSON_SCHEMA_H

#include <jansson.h>

int schema_apply_defaults(json_t *root_schema, json_t *schema, json_t *value);
int schema_prune_extra(json_t *root_schema, json_t *schema, json_t *value);
int schema_validate(json_t *root_schema, json_t *schema, json_t *value, char *err, size_t err_len);
json_t *schema_resolve_ref(json_t *root_schema, const char *ref);

#endif
