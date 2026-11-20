# Minutes Agent C: Detailed Deployment and Porting Guide

This guide walks through creating the Linux executable bundle on an
internet-connected build machine, transferring it to the air-gapped VM, running
it in `screen`, and understanding how the native C service relates to the
Python implementation.

## Deployment Model

The build machine creates a Debian 12 Linux x86_64 bundle using Docker. The
bundle contains the C executable, a launcher, non-glibc shared libraries,
certificate data, and runtime resources. Transfer that archive to the VM; no
compiler, Docker installation, package installation, or Internet access is
required on the VM.

The VM must still have network connectivity to its LLM endpoint. The model
server itself is not included in the archive.

## 1. Prepare the Connected Build Machine

Use a machine with:

- Docker installed and running.
- The current Minutes Agent checkout, including the `c/` directory.
- Internet access from Docker to download the Debian 12 image and build
  dependencies.
- `tar` available on the host.

The host can be macOS or Linux. The Docker build explicitly targets
`linux/amd64` for the Linux x86_64 VM.

## 2. Create the Executable Tar

From the Minutes Agent project root, run:

```bash
./c/binary-build/build-minutes-agent-c-bundle.sh
```

The script:

1. Builds the C source in a Debian 12 Linux x86_64 container.
2. Collects the executable, runtime shared libraries, certificate bundle, and
   required JSON resources.
3. Checks that the launcher runs in a clean Debian 12 container.
4. Creates `minutes-agent-c-linux-x86_64.tar.gz` in the project root.

Confirm that the archive exists and can be listed:

```bash
ls -lh minutes-agent-c-linux-x86_64.tar.gz
tar -tzf minutes-agent-c-linux-x86_64.tar.gz | head
```

The archive contains a `minutes-agent-c.dist/` directory with this structure:

```text
minutes-agent-c.dist/
  minutes-agent-c       # launcher
  bin/minutes-agent-c   # compiled service
  lib/                  # bundled non-glibc libraries
  certs/                # certificate bundle
  resources/            # task reference data
  test-all-tasks.sh
  DEPLOYMENT.md
```

## 3. Transfer the Archive to the VM

Move `minutes-agent-c-linux-x86_64.tar.gz` from the connected build machine to
the VM using the approved transfer mechanism for the air-gapped environment.
For the commands below, place it in `/mnt/data/minutes-agent/`.

## 4. Extract on the VM

The target is Debian 12 x86_64. The VM does not need `gcc`, Docker, development
libraries, or package-manager access.

```bash
mkdir -p /mnt/data/minutes-agent
cd /mnt/data/minutes-agent
tar -xzf minutes-agent-c-linux-x86_64.tar.gz
cd minutes-agent-c.dist
```

Run the launcher from this directory. Keep `bin/`, `lib/`, `resources/`, and
`certs/` beside it; the launcher sets library/certificate paths and uses the
correct working directory for resources.

## 5. Start the Agent in `screen`

Create a named screen session:

```bash
screen -S minutes-agent
```

Inside the session, start the service. The endpoint and model below are the
current Minutes VM settings; change them if the VM uses different values.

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
  --disable-thinking true \
  --tasks dimension_summary,purchase_behavior_summary
```

Detach while keeping the process running with `Ctrl-A`, then `D`. Reattach
later with:

```bash
screen -r minutes-agent
```

## 6. Verify the Deployment

Check the health and API contract from the VM:

```bash
curl -fsS http://127.0.0.1:8067/health
curl -fsS http://127.0.0.1:8067/openapi.json
```

Then send real LLM-backed requests for each task enabled in this deployment:

```bash
./test-all-tasks.sh http://127.0.0.1:8067
```

The test runner needs `curl` on the VM. It makes one inference request per
enabled task and uses a 180-second timeout by default; set `CURL_MAX_TIME` to
change it. If the agent is reachable from another machine, use that machine's
address instead of `127.0.0.1`.

## Python-to-C Port Context

The C service is a native reimplementation of task and service behavior; it is
not a Python wrapper and does not launch the Python application. HTTP handling,
JSON schema validation, task preparation and response formatting, LLM request
construction, retries, and runtime configuration are implemented in C. Task
prompts and schemas are compiled into the C executable, and the VM needs no
Python interpreter or Python packages.

The current C service exposes two task APIs: `dimension_summary` and
`purchase_behavior_summary`. The Python project has additional task
configurations, so this particular C bundle does not represent every route in
the Python service. For the two included tasks, the C implementation carries
the task prompts, schemas, token limits, Qwen thinking setting, and relevant
input/output processing into its native registry and C logic.

Python edits do not automatically change the C implementation. When task
behavior changes, update the corresponding C prompt/schema or logic, rebuild
the executable tar, and validate the affected endpoint. The checked-in C
sources and generated task registry are sufficient to build and run the C
service; no source-generation tool is needed on the VM.

## Runtime Notes

- The bundle targets Debian 12 x86_64 and uses the VM's glibc and dynamic
  loader. It is not a macOS executable.
- The service listens on port `8067` in the command above. Make sure the port is
  permitted by the VM's local firewall and any network rules.
- A local `502` generally means an upstream LLM request or generated response
  failed. Check that the configured endpoint is reachable from the VM and
  inspect the response body and service logs.
- A local `422` generally means the request JSON does not match the task input
  schema. The running `/openapi.json` describes the available request
  contracts.
