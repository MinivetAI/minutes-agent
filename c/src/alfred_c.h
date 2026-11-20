#ifndef FOOD_AGENT_ALFRED_C_H
#define FOOD_AGENT_ALFRED_C_H

#include <jansson.h>
#include <pthread.h>

typedef struct {
    char *base_url;
    char *model;
    char *api_key;
    json_t *extra_payload;
    int max_tokens;
    int max_concurrent;
    double timeout_seconds;
    int retries;
    double backoff_seconds;
    int allow_unguided_repair;
    pthread_mutex_t limiter_mu;
    pthread_cond_t limiter_cv;
    int limiter_in_use;
} AlfredServer;

typedef struct {
    int status;
    char *body;
    char *error;
} AlfredHttpResult;

int alfred_server_init(AlfredServer *server, const char *base_url, const char *model,
                       const char *api_key, int max_concurrent, double timeout_seconds,
                       int max_tokens, int retries, double backoff_seconds, int disable_thinking,
                       int allow_unguided_repair, const char *extra_payload_json, char **error);
void alfred_server_destroy(AlfredServer *server);

json_t *alfred_task_do(AlfredServer *server, const char *instruction, const char *output_model,
                       const char *output_schema_json, json_t *input, int max_tokens,
                       int repair_attempts, char **error);

json_t *alfred_task_do_with_timeout(AlfredServer *server, const char *instruction,
                                    const char *output_model, const char *output_schema_json,
                                    json_t *input, int max_tokens, int repair_attempts,
                                    double timeout_seconds, char **error);

json_t *alfred_task_do_with_extra_and_timeout(AlfredServer *server, const char *instruction,
                                              const char *output_model, const char *output_schema_json,
                                              json_t *input, int max_tokens, int repair_attempts,
                                              double timeout_seconds, const char *extra_payload_json,
                                              char **error);

json_t *alfred_build_payload(AlfredServer *server, json_t *messages, const char *output_model,
                             const char *output_schema_json, int max_tokens, int guided, char **error);

#endif
