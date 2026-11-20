# Minutes Agent C: Linux x86_64 Bundle

Build the Debian 12 Linux x86_64 executable archive on a connected machine
with Docker:

```bash
./c/binary-build/build-minutes-agent-c-bundle.sh
```

This creates `minutes-agent-c-linux-x86_64.tar.gz` in the project root. The
archive includes the launcher, C executable, required non-glibc shared
libraries, certificate bundle, task resources, and test runner. The target VM
does not need Docker, GCC, package installation, or Internet access to start
the agent. It must have a compatible glibc and be able to reach the configured
LLM endpoint.

On the VM, extract the archive and start the launcher from the extracted
directory:

```bash
tar -xzf minutes-agent-c-linux-x86_64.tar.gz
cd minutes-agent-c.dist
./minutes-agent-c \
  --provider qwen \
  --vllm-url http://10.116.13.247:9000/v1 \
  --model Qwen35 \
  --host 0.0.0.0 \
  --port 8067 \
  --max-concurrent 64 \
  --disable-thinking true
```

See `DEPLOYMENT.md` inside the archive or
`c/docs/MINUTES_AGENT_DEPLOYMENT.md` in the source tree for the complete VM
workflow and verification commands.
