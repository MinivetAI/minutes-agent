# Minutes Agent C Source

This directory contains the standalone C implementation of the deployable
`minutes-agent` service. Build its Linux bundle on an internet-connected
machine, then transfer and run that bundle on the target VM. The generated task
metadata is checked in at `generated/tasks_generated.c` and
`generated/tasks_generated.h`.

## Build and Deploy

Create the Linux executable bundle on an internet-connected build machine with
Docker. From the project root, run:

```bash
./c/binary-build/build-minutes-agent-c-bundle.sh
```

This creates `minutes-agent-c-linux-x86_64.tar.gz`. Transfer that archive to
the air-gapped Debian 12 x86_64 VM, extract it, and run the bundled launcher:

```bash
tar -xzf minutes-agent-c-linux-x86_64.tar.gz
cd minutes-agent-c.dist
./minutes-agent-c \
  --provider qwen \
  --vllm-url http://<vllm-host>:9000/v1 \
  --model Qwen35 \
  --host 0.0.0.0 \
  --port 8067 \
  --max-concurrent 64
```

The VM does not need Docker, GCC, development packages, or Internet access.
It must be able to reach the configured LLM endpoint. For the screen-session
steps and health checks, see `docs/MINUTES_AGENT_DEPLOYMENT.md`.

## What Is Included

- HTTP endpoints for `/`, `/health`, `/openapi.json`, `/docs`, `/redoc`, and
  every generated task endpoint.
- OpenAI-compatible `/chat/completions` client with JSON-schema response
  format, retries, repair prompts, local schema validation, and shared
  concurrency.
- Minutes prompt preparation and postprocess checks implemented in C,
  including dimension-summary sentence formatting.
- Query context resources:
  - `resources/indian_context.json`
  - `resources/brand_context.json`
  - `resources/category_jumps.v1.json`
- `resources/dimension-reference.json` for `dimension_summary`.
- Generated task prompts and JSON schemas in C source files.

The C runtime exposes exactly two task APIs:
`dimension_summary` and `purchase_behavior_summary`.

## Runtime Configuration

| Env var | CLI flag | Purpose |
| --- | --- | --- |
| `MINUTES_AGENT_TASKS` | `--tasks` | Comma-separated enabled task names |
| `MINUTES_AGENT_PROVIDER` | `--provider` | `qwen`, `vllm`, `openai`, or `perplexity` |
| `MINUTES_AGENT_VLLM_URL` | `--vllm-url` | OpenAI-compatible `/v1` base URL |
| `MINUTES_AGENT_PERPLEXITY_URL` | `--perplexity-url` | Perplexity API base URL |
| `MINUTES_AGENT_MODEL` | `--model` | Model sent in LLM payloads |
| `MINUTES_AGENT_HOST` | `--host` | Bind address |
| `MINUTES_AGENT_PORT` | `--port` | Bind port |
| `MINUTES_AGENT_MAX_CONCURRENT` | `--max-concurrent` | HTTP and LLM concurrency |
| `MINUTES_AGENT_MAX_REQUEST_BYTES` | `--max-request-bytes` | Request body cap |
| `MINUTES_AGENT_LLM_TIMEOUT_SECONDS` | `--llm-timeout-seconds` | Per task timeout |
| `MINUTES_AGENT_LLM_MAX_TOKENS` | `--llm-max-tokens` | Default max tokens |
| `MINUTES_AGENT_LLM_RETRIES` | `--llm-retries` | LLM transport retry count |
| `MINUTES_AGENT_LLM_BACKOFF_SECONDS` | `--llm-backoff-seconds` | Retry backoff base |
| `MINUTES_AGENT_DISABLE_THINKING` | `--disable-thinking` | Adds Qwen `enable_thinking=false` |
| `MINUTES_AGENT_LLM_EXTRA_PAYLOAD_JSON` | `--llm-extra-payload-json` | Extra top-level LLM JSON |
