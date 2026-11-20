# Minutes Agent C: Linux x86_64 bundle

This executable bundle is built for Debian 12 (Bookworm), Linux x86_64. It
includes its non-glibc shared-library dependencies, so deployment does not
need apt, GCC, or network access. It uses the system glibc and Linux
dynamic loader supplied by Debian 12. It is not a macOS binary.

Extract the archive and start the executable directly with the bundled shared libraries:

```bash
tar -xzf minutes-agent-c-linux-x86_64.tar.gz
cd dist-linux-x86_64
LD_LIBRARY_PATH="$PWD/lib" ./minutes-agent-c \
  --provider qwen \
  --vllm-url http://10.116.13.247:9000/v1 \
  --model Qwen35 \
  --host 0.0.0.0 \
  --port 8067 \
  --max-concurrent 64 \
  --tasks dimension_summary,purchase_behavior_summary
```

The archive includes the C HTTP agent executable, shared libraries, and required
resource JSON files. The vLLM endpoint must be reachable
from the VM at runtime; the bundle itself does not require Internet access.

To call each supported HTTP task once through the agent and its configured LLM, run:

```bash
./test-all-tasks.sh http://localhost:8067
```

The test runner requires `curl`, makes 2 sequential inference requests, and
reports each task's HTTP status. Set `CURL_MAX_TIME` to change its per-request
timeout (default: 180 seconds).
