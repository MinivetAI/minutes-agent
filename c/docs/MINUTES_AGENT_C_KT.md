# Minutes Agent C: Overview

## Purpose

The Minutes Agent is a standalone C HTTP service. It accepts JSON requests,
validates them, sends task-specific prompts to a configured OpenAI-compatible
LLM endpoint, and returns structured JSON responses.

This guide covers these two task APIs:

| Task | Endpoint | Input | Response |
| --- | --- | --- | --- |
| `dimension_summary` | `POST /v1/llm/enrich/dimension-summary` | `{"dimensions":[{"key":"...","value":["..."]}]}` | `{"summary":"..."}` |
| `purchase_behavior_summary` | `POST /v1/llm/enrich/purchase-behavior-summary` | `{"verticals":[{"vertical":"...","products":[{"title":"...","type":"..."}]}]}` | `{"summary":"..."}` |

The full request and response contracts are available from the running service
at `GET /openapi.json`.

## Source Overview

- `src/main.c`: service configuration, HTTP routes, and request handling.
- `src/minutes_logic.c`: task-specific preparation and response checks.
- `src/json_schema.c`: JSON defaults and schema validation.
- `generated/tasks_generated.c` and `.h`: task prompts, schemas, routes, and
  per-task settings.
- `resources/`: runtime reference and context data.

## Build

Create the Linux executable bundle on an internet-connected machine. Transfer
the resulting `minutes-agent-c-linux-x86_64.tar.gz` archive to the air-gapped
Debian 12 x86_64 VM, then extract it there:

```bash
tar -xzf minutes-agent-c-linux-x86_64.tar.gz
cd minutes-agent-c.dist
```

The VM does not need Docker, GCC, development packages, or Internet access. It
must be able to reach the configured LLM endpoint.

## Run

The following command binds the agent to port `8067` and enables the two task
routes documented above:

```bash
./minutes-agent-c \
  --provider qwen \
  --vllm-url http://10.116.13.247:9000/v1 \
  --model Qwen35 \
  --host 0.0.0.0 \
  --port 8067 \
  --tasks dimension_summary,purchase_behavior_summary
```

The VM must be able to reach the configured LLM endpoint. For Debian 12
Linux x86_64, the prebuilt bundle includes the executable, required
non-glibc shared libraries, and runtime resources. See
the Linux bundle deployment instructions for the launch command.

## Check the Service

Check health and view the API contract:

```bash
curl -fsS http://localhost:8067/health
curl -fsS http://localhost:8067/openapi.json
```

Send a dimension-summary request through the agent and its configured LLM:

```bash
curl -i -X POST http://localhost:8067/v1/llm/enrich/dimension-summary \
  -H 'Content-Type: application/json' \
  -d '{"dimensions":[{"key":"active_or_special_ingredients","value":["chilli","lemon"]},{"key":"sugar_claim","value":["sugar_free"]}]}'
```

Send a purchase-behavior request:

```bash
curl -i -X POST http://localhost:8067/v1/llm/enrich/purchase-behavior-summary \
  -H 'Content-Type: application/json' \
  -d '{"verticals":[{"vertical":"Dairy","products":[{"title":"Toned Milk 1 L","type":"toned milk"},{"title":"Full Cream Milk 1 L","type":"full cream milk"}]}]}'
```

## Measure LLM Latency and QPS

`scripts/benchmark_llm.py` defaults to benchmarking both the
`dimension_summary` and `purchase_behavior_summary` tasks through the running
Minutes Agent, reporting separate QPS and latency percentiles for each. These
are full task request measurements, including agent preparation and
validation. The dimension-summary benchmark fixture uses 15 BabyCare
dimensions from the supplied catalog, with representative example values (and
`true` for boolean dimensions), to exercise a larger request:

```bash
python3 scripts/benchmark_llm.py --base-url http://localhost:8067 \
  --requests 100 --concurrency 8
```

The script defaults to 50 measured requests, concurrency 1, and 2 warmup
requests per task. Use `--task dimension_summary` or
`--task purchase_behavior_summary` to run only one task. Increase
`--concurrency` to measure throughput under parallel load. The `--requests`,
`--warmup`, and `--timeout` options are configurable. QPS is successful
responses divided by measured wall time; latency is measured from sending each
task request through reading its response.

For raw model-server latency that excludes Minutes Agent work, use
`--mode direct-llm` with the model endpoint, for example:

```bash
python3 scripts/benchmark_llm.py --mode direct-llm \
  --base-url http://10.116.13.247:9000/v1 --model Qwen35 \
  --requests 100 --concurrency 8
```

Direct mode uses the configurable `--prompt` and `--max-tokens` options. For
authenticated model endpoints, set `MINUTES_AGENT_API_KEY`, `OPENAI_API_KEY`,
`VLLM_API_KEY`, or pass `--api-key`.

## Runtime Notes

- The default service port is `8067`; `--host`, `--port`, `--model`,
  `--vllm-url`, and `--tasks` can be supplied as command-line flags.
- The default provider is `qwen`. Qwen thinking is disabled by default unless
  explicitly overridden.
- Task-specific prompts, schemas, and output limits are held in the generated C
  task registry.
- A `422` response generally indicates invalid request JSON or fields. A `502`
  response generally indicates an LLM request or generated-response failure;
  inspect the response body and service logs for details.
- Resource paths are relative to the current working directory. Run the
  executable from the deployment directory containing `resources/`.
