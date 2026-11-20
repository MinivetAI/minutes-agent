#ifndef MINUTES_AGENT_LOGIC_H
#define MINUTES_AGENT_LOGIC_H

#include <jansson.h>
#include <stddef.h>

#include "tasks_generated.h"

typedef struct {
    char *tasks;
    char *provider;
    char *vllm_url;
    char *perplexity_url;
    char *model;
    char *host;
    char *indian_context_file;
    char *brand_context_file;
    char *category_jumps_file;
    char *dimension_reference_file;
    char *llm_extra_payload_json;
    int port;
    int max_concurrent;
    size_t max_request_bytes;
    double llm_timeout_seconds;
    int llm_max_tokens;
    int llm_retries;
    double llm_backoff_seconds;
    int disable_thinking;
    int disable_thinking_configured;
    int allow_unguided_repair;
    int list_tasks;
    int reload;
} AppConfig;

void load_dotenv_file(const char *path);
char *xstrdup(const char *s);
const char *env_default(const char *name, const char *fallback);
int env_int_default(const char *name, int fallback);
double env_double_default(const char *name, double fallback);
int env_bool_default(const char *name, int fallback);

const MinutesTaskDef *find_task_by_name(const char *name);
const MinutesTaskDef *find_task_by_endpoint(const char *endpoint, const char *enabled_csv);
int task_enabled(const char *enabled_csv, const char *task_name);

json_t *prepare_input_for_task(const MinutesTaskDef *task, json_t *input, const AppConfig *cfg, char **error);
json_t *post_process_result(const MinutesTaskDef *task, json_t *result, json_t *prepared,
                            const AppConfig *cfg, char **error);
json_t *apply_response_transform(const MinutesTaskDef *task, json_t *result);

char *json_dumps_compact(json_t *value);
char *http_error_json(const char *task, const char *error_type, const char *message);

#endif
