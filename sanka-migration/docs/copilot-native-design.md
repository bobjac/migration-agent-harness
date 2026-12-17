---
title: Secure Copilot-native migration
description: Run and interpret the Notebook 21 development experiment.
---

## Run Notebook 21

1. Open the repository in VS Code on `feature/sanka-migration` and start Docker Desktop with Linux containers. Build the coding image from the repository root:

   ```powershell
   docker build --platform linux/amd64 --tag sanka-nb21:runtime-1.0.118 .\sanka-migration\sandbox
   ```

2. Select the repository `.venv` kernel in [Notebook 21](../notebooks/21_copilot_native_coding_agent.ipynb).
   Leave `RUN_LIVE` and `EXPORT_CLOUD_TRACES` false, restart the kernel, and run all cells.
   The installed Python SDK must be `2.0.5`; the notebook uses the same pinned Sanka checkout as Notebook 20.
3. Before you enable live inference, use Notebook 18's `FOUNDRY_PROJECT_ENDPOINT` and
   `FOUNDRY_MODEL` in the ignored `.env` or process environment. The model must be
   `claude-opus-5-5`. Authenticate the host Azure CLI with your approved identity.
   Confirm that the development fixture can be sent to that deployment.
4. Restart and run all cells with `RUN_LIVE=True` only after local qualification passes.
   Keep cloud traces off unless you want to send metadata to the Application Insights
   resource already connected to the Foundry project. Use the existing
   `sanka-copilot-native` external-agent identity and Notebook 20B's connection configuration.

## Execution and inference boundaries

The host SDK starts `docker exec -i … copilot-runtime` via
`RuntimeConnection.for_spawned_stdio`. The Linux runtime owns tool discovery,
execution, and session state. The agent gets the source fixture and development
dependencies, not the host repository, reference solutions, evaluator, or credentials.

The coding container has no network interface other than loopback. `CopilotRequestHandler`
intercepts inference over SDK stdio and issues HTTPS from the host. There is no
listener, bridge network, or `host.docker.internal` exception. The host handler
accepts one exact Anthropic Messages route and one configured model, with request,
concurrency, size, token and time limits. It rebuilds the upstream request without
runtime-supplied headers or credentials. Direct shell HTTP requests cannot reach
it. Anything received through the SDK inference bridge has the same restrictions.

The SDK exposes a separate nested process sandbox. With unchanged Docker
restrictions, Bubblewrap returned `No permissions to create a new namespace`.
Notebook 21 explicitly uses Docker as the process boundary instead of enabling
nested sandboxing or granting extra privileges. The SDK permission callback is
an additional tool check, not a way to confine arbitrary shell commands.

Docker, the pinned image and Copilot binaries, and the host SDK parsing the runtime
protocol are trusted. The broker bounds the data it accepts after SDK deserialization;
it does not replace the SDK RPC parser or impose a hard host memory or billing cap.
Use Docker within the workstation's approved threat model.

## Candidate recovery and independent evaluation

A read-only keeper holds the 32 MiB workspace tmpfs until export. The orchestrator
removes the coding container before reading an archive from the keeper. The host
rejects unknown paths, links, special files, changed originals, and excess payload
before writing to a fresh temporary directory. The shared harness audits again and
freezes the candidate. A cancelled kernel process may leave resources: inspect
only the matching `nb21-` worker, keeper, and volume before removing them.

Generation, artifact, and acceptance statuses are different. After a deadline,
the adapter attempts to recover output with bounded cleanup operations.
An independent evaluation infrastructure error must not trigger a new generation.
Inspect the existing evidence and retry the same candidate digest using Notebook
20's evaluator retry pattern once any stale evaluator writers have stopped.

## Mandatory development verification

Before normal completion, `verify_development` runs the original source
regressions, migrates a temporary SQLite database under `/tmp`, and starts
`target_app:app` in a fresh Python process. It exercises the public source's
`GET /api/widgets/` route and checks for prohibited serving modules during
startup and request handling. Keep the original Django settings and tests
unchanged. Using the Django ORM is allowed; loading DRF indirectly through
the source settings is not.

The verifier is independent of the coding agent framework. Notebook 21 sends
only a fixed development outcome back to the same session and allows at most
two repairs within the existing deadline and broker budget. A development
failure does not invalidate a safe frozen artifact or replace independent
acceptance. The journal and traces record development outcomes and timing,
repair counts, and observed SDK tool spans, not command text or test output.

## Interpret results

The mock exercises transport and scripting, not migration reasoning, paid Foundry
compatibility, acceptance quality, or cost. Compare the live development run with
Notebook 18 only after confirming equivalent task, deployment, and acceptance
gates. Development feedback and available tools intentionally differ. Do not sum
SDK and provider usage or compare controlled tool counts with native calls as
equivalent units. No held-out workload is involved.
