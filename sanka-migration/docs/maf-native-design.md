---
title: Capability-optimized MAF experiments
description: Run and compare the isolated 22A coding agent and 22B workflow.
---

## Run the experiments

1. Start Docker Desktop in Linux container mode. Use the same local coding
   image as [Notebook 21](../notebooks/21_copilot_native_coding_agent.ipynb).
   If it is missing, use the build command in the
   [Copilot-native design](./copilot-native-design.md).
2. Select the repository `.venv` kernel in
   [Notebook 22A](../notebooks/22a_maf_native_coding_agent.ipynb) and
   [Notebook 22B](../notebooks/22b_maf_native_workflow.ipynb). Run all with
   `RUN_LIVE=False` and `EXPORT_CLOUD_TRACES=False`. The notebook checks
   verify `agent-framework-core==1.26.0` and
   `agent-framework-foundry==1.16.2` without upgrading dependencies.
3. Use your existing host Azure CLI identity and the same
   `FOUNDRY_PROJECT_ENDPOINT` and `FOUNDRY_MODEL=claude-opus-5-5` as the earlier
   notebooks. After local qualification, approve disclosure of the development
   fixture to that deployment, enable `RUN_LIVE`, restart and run all.
   Enable cloud export only when needed. It uses the existing Application
   Insights connection and `sanka-maf-native` identity.

## Shared design

MAF reasoning and authentication stay on the host. The only model-controlled
code runs in Notebook 21's network-disabled Docker workspace. There is no
MAF inference broker. The native MAF function loop gets a shell for exploration,
search, reading, editing and tests; a convenience writer for root
`target_*.py`; and the shared development checker. Shell access can change
source inside the sandbox, but export rejects changed originals, extra files
and unsafe entries. Source tests and settings remain part of the frozen input.

Both experiments request medium reasoning via Foundry Responses options and
use the common 900-second generation deadline. The route and tool serialization
differ from Copilot's Anthropic Messages transport; equal requested effort
does not prove equal effective reasoning. Each SDK model call shares the
Notebook 21 request-count and output-token limits. The MAF function loop allows
up to 128 function calls per turn instead of the controlled harness's 40
operations. The ordinary command limit is 60 seconds or the remaining
generation budget, whichever is shorter. Shell input and returned output
are each limited to 16 KiB, and the shell caps output files at 256 KiB.
Docker remains the security boundary, not the command wrapper or tool schema.

22A continues one MAF session in a small host loop. 22B uses a MAF
`WorkflowBuilder` graph with typed executors, conditional edges and the same
session. Both permit two repairs and only share development check outcomes.
Independent grading stays outside the loop. The live configuration switch is
the approval boundary; no workflow stage grants new privileges.

## What recovery demonstrates

22B's separate offline experiment writes a smoke-only target, stops the
original workspace's writers, and pairs an audited archive with a digest in
MAF workflow state. It cancels during the next executor, opens a new
`FileCheckpointStorage`, stages a new Docker workspace, checks the restored
digest and resumes verification without rerunning implementation. The
checkpoint and snapshot are temporary local data. This does not demonstrate
atomic crash recovery, paid chat history persistence, or safe replay of
arbitrary side effects. Live comparisons do not enable checkpoints or include
the recovery time.

## Interpret the evidence

The local journal reports exclusive timing slices plus per-turn and per-stage
durations, including repair turns. Do not add those nested durations to the
exclusive totals. SDK model-call wall time includes network and SDK overhead;
internal provider compute and retries are not separately observed. Sandbox
setup, stop-and-export, cleanup and unattributed time stay visible. The
evaluator runs outside generation and uses the existing timeout and frozen
candidate identity.

For an empty export, run the final diagnostics cell in Notebook 22A after
setup, without running live generation. `EMPTY` means the export passed audit
but contained no target files; `NOT_STARTED` means the evaluator did not run.
Successful sandbox startup, export and cleanup distinguish this from a Docker
failure. Check inference wall time separately from shell failures. New runs
record shell exit codes or exception types, but not raw commands or output.

Count SDK response usage once per call, never also the aggregated agent
response. Observed tokens are not billing; coverage and costs remain unknown.
Compare gate outcomes and provenance before comparing time or usage.
The notebook lists matching historical verdicts without picking only passing
attempts. For developer experience, compare the code and tests needed to
build MAF's coding tools against Copilot's native features, then compare the
workflow's explicit transitions and recoverability against its extra code,
snapshot coordination and debugging overhead.
