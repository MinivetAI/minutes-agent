# Minutes Agent C Deployment

This guide builds a Linux executable bundle on a connected build machine and
runs it on an air-gapped Debian 12 x86_64 VM. The VM does not need Docker, GCC,
development packages, or Internet access. It must be able to reach its LLM
endpoint over the network.

## Build the Bundle

On the build machine, install Docker and ensure Docker can pull Debian 12 base
images and install the C build dependencies. From the Minutes Agent project
directory, run:

```bash
./c/binary-build/build-minutes-agent-c-bundle.sh
```

The script compiles the C service for Linux x86_64, collects the runtime shared
libraries and resource files, and checks the result in a clean Debian 12
container. It creates:

```text
minutes-agent-c-linux-x86_64.tar.gz
```

The build machine's architecture does not need to be Linux; Docker builds the
target as `linux/amd64`.

## Transfer and Extract

Transfer the tar archive to the VM using your approved file-transfer method.
On the VM:

```bash
mkdir -p /mnt/data/minutes-agent
cd /mnt/data/minutes-agent
tar -xzf /path/to/minutes-agent-c-linux-x86_64.tar.gz
cd minutes-agent-c.dist
```

The extracted folder contains the launcher, executable, shared libraries,
resource files, and a copy of this deployment guide.

## Run in Screen

Start a named screen session:

```bash
screen -S minutes-agent
```

Inside the screen session, launch the agent with the VM's LLM endpoint and
model. The command below uses the current Minutes VM endpoint; change those
two values if the VM is configured differently.

```bash
./minutes-agent-c \
  --provider qwen \
  --vllm-url http://10.116.13.247:9000/v1 \
  --model Qwen35 \
  --host 0.0.0.0 \
  --port 8067 \
  --max-concurrent 64 \
  --llm-timeout-seconds 300 \
  --llm-retries 3 \
  --llm-backoff-seconds 0.5 \
  --disable-thinking true
```

The launcher sets the shared-library and certificate paths and starts the
service from the extracted directory so its resources are found. Detach from
the running session with `Ctrl-A`, then `D`. Reattach with:

```bash
screen -r minutes-agent
```

## Verify

From the VM, check that the service is listening and that the LLM-backed task
requests work:

```bash
curl -fsS http://127.0.0.1:8067/health
curl -fsS http://127.0.0.1:8067/openapi.json
./test-all-tasks.sh http://127.0.0.1:8067
```

The task test script requires `curl` on the VM and sends an inference request
for each enabled task. The default request timeout is 180 seconds; set
`CURL_MAX_TIME` to change it.

## Notes

- The bundle uses the VM's system glibc and dynamic loader. It is built for
  Debian 12 x86_64 and is not a macOS binary.
- The model server is not included in the bundle. The LLM endpoint must be
  reachable from the VM.
- Keep the extracted `resources/`, `lib/`, and `certs/` directories beside the
  launcher and `bin/` directory.
