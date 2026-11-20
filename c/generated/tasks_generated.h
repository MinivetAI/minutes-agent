#ifndef MINUTES_AGENT_GENERATED_TASKS_H
#define MINUTES_AGENT_GENERATED_TASKS_H

#include <stddef.h>

typedef struct MinutesTaskDef {
    const char *name;
    const char *endpoint;
    const char *input_model;
    const char *output_model;
    const char *response_model;
    const char *instruction;
    const char *input_schema_json;
    const char *output_schema_json;
    const char *response_schema_json;
    int max_tokens;
    int repair;
    int postprocess_retries;
    const char *prepare;
    const char *postprocess;
    const char *drop_fields_csv;
    const char *request_extra_json;
} MinutesTaskDef;

extern const MinutesTaskDef MINUTES_TASKS[];
extern const size_t MINUTES_TASK_COUNT;

#endif
