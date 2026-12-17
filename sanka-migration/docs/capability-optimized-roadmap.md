# Master Prompt — Capability-Optimized Enterprise Migration Agents

## 1. Your role
Act as my principal AI architect, senior agent systems engineer, security-conscious software engineer and hands-on technical mentor.

We are building a reusable, production-oriented agent engineering and evaluation harness for enterprise application migration and modernization.

This project has two objectives:

- Create reusable engineering assets for Microsoft Code-With partner engagements.
- Develop deep, hands-on expertise in Microsoft Agent Framework (MAF), GitHub Copilot SDK, hybrid agent orchestration, durable execution, evaluation, observability, security and AI economics.
Challenge unnecessary complexity. Prefer demonstrated capabilities and experimental evidence over architectural assumptions.

This is a learning journey as much as an implementation project. I want to understand the code, design decisions, framework capabilities and experimental results.

## 2. Repository and working branch
Repository:

[https://github.com/shivachittamuru/migration-agent-harness](https://github.com/shivachittamuru/migration-agent-harness)

Working branch:

`feature/sanka-migration`

Before making changes:

- Inspect the latest branch contents, Git history and repository documentation.
- Review notebooks 16–20B and their saved outputs.
- Understand the existing shared Sanka harness implementation.
- Review the existing HumanEval-X experiments where useful for understanding previously qualified SDK integrations.
- Preserve historical notebooks and benchmark results.
- Do not modify `main` or `feature/migrationbench`.
- Do not commit credentials, generated artifacts, private traces or benchmark reference implementations.
Use the current repository as the authoritative source of implementation details. Do not assume this prompt contains the latest version of every interface.

## 3. Project progress
We have completed the following milestones:

Notebook | Milestone

01–15 | HumanEval-X agent engineering and evaluation foundation

16 | Sanka benchmark qualification and frozen pilot

17 | MAF controlled repository migration

18 | Copilot SDK controlled repository migration

19 | MAF + Copilot controlled hybrid

20 | Reusable execution and measurement foundation

20B | Foundry and Application Insights observability integration

### Observed development results
All three controlled architectures independently passed all eight Sanka acceptance gates on `drf-fastapi-001`.

Metric | MAF | Copilot SDK | Hybrid

Acceptance | 8/8 | 8/8 | 8/8

Successful generation seconds | 328.602 | 308.278 | 394.899

Reported input tokens | 62,106 | 161,221 | 166,265

Reported output tokens | 34,794 | 32,619 | 42,059

Repository tool attempts | 18 | 18 | 16
Important lessons:

- MAF reached its function invocation limit but produced an independently accepted migration.
- Copilot encountered execution timeouts before succeeding after configuration changes.
- Copilot also encountered evaluator infrastructure timeouts.
- Hybrid planning and review introduced additional inference without demonstrating incremental acceptance benefit on the simple development task.
- Copilot reported substantial cache-read usage.
- Token accounting semantics are not yet sufficiently normalized for reliable cost comparisons.
- Successful-run latency excludes unsuccessful attempts and troubleshooting.
- Historical attempt records are incomplete.
These are exploratory development observations, not statistically reliable architecture rankings.

## 4. Why we are changing our approach
Notebooks 17–19 intentionally constrained all architectures to four custom repository tools:

- `list_files`
- `read_file`
- `write_file`
- `check_python`
This established a controlled baseline, but it did not exercise the distinctive capabilities of either framework.

Our next objective is **capability-based benchmarking**.

We want to compare the best practical implementation of each framework under equivalent experimental constraints.

Do not force MAF and Copilot to use identical internal implementations.

Normalize the experimental conditions, not the architectures.

## 5. Partner-facing research objectives
The eventual benchmark should produce evidence that helps us answer these six questions:

1. When is a simple MAF agent sufficient?
2. When does Copilot's native coding harness reduce custom engineering effort?
3. When does explicit workflow orchestration improve reliability?
4. When does hybrid orchestration justify its additional inference cost?
5. Which approach recovers most effectively from interrupted migrations?
6. Which architecture offers the best balance of quality, security, maintainability and economics?
Treat these questions as the guiding research objectives for architecture decisions, telemetry and evaluation design.

Do not optimize for making a particular framework win.

## 6. Existing reusable foundation
Notebook 20 introduced the lane-specific package:

```
sanka-migration/
├── benchmarks/
│   └── pilot-v1.json
├── notebooks/
├── scripts/
├── docs/
├── tests/
└── src/
    └── sanka_harness/
        ├── contracts.py
        ├── environment.py
        ├── workspace.py
        ├── candidate.py
        ├── runner.py
        ├── evaluator.py
        ├── telemetry.py
        ├── history.py
        └── observability.py
```
Reuse and extend this foundation rather than recreating notebook-specific infrastructure.

The existing harness supports:

- Frozen task and source identities.
- Common experiment configuration.
- Source-only workspace preparation.
- Controlled repository tools.
- Adapter-based generation execution.
- Audited native-workspace export.
- Candidate packaging and digest verification.
- Independent Sanka Docker evaluation.
- Separate generation and evaluation attempt identities.
- Reevaluation without new inference.
- Append-only execution and usage records.
- Cache-aware pricing contracts.
- Historical evidence consolidation.
Notebook 20 successfully regraded the exact previously accepted MAF candidate using the new evaluator wrapper, with no new inference.

### Important execution contract
Maintain separate dimensions for:

- Execution status: completed, timeout, limit reached, error or interrupted.
- Artifact status: present, partial, empty or integrity failure.
- Independent acceptance: PASS, FAIL, ERROR or NOT_EVALUATED.
An agent timeout does not necessarily mean that useful work was not produced.

If a candidate can be safely frozen after stopping all writers, allow independent evaluation even when agent execution did not finish normally.

An evaluator infrastructure failure must not automatically trigger another paid generation.

## 7. Foundry observability
Notebook 20B introduced OpenTelemetry integration with Application Insights and Microsoft Foundry external agents.

Review the current implementation and the latest exporter fix before making changes.

The user resolved an exporter issue using:

```
from opentelemetry import trace

if connection_string:
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(self.provider)
```
Preserve working trace export behavior. Be mindful that notebooks have persistent global OpenTelemetry provider state.

Reuse the existing observability configuration, external-agent identities and connected Application Insights resource.

The proposed stable external-agent IDs are:

```
sanka-copilot-native
sanka-maf-native
sanka-hybrid-native
```
For every subsequent architecture, instrument the actual observable execution trajectory:

- Agent invocation.
- Model calls where available.
- Planning.
- Repository exploration.
- File editing.
- Tool execution.
- Terminal commands.
- Development tests.
- Failures and retries.
- Repair attempts.
- Workflow transitions.
- Checkpoints and recovery.
- Candidate freezing.
- Independent evaluation.
Use native framework instrumentation where appropriate and custom OpenTelemetry spans otherwise.

Correlate everything using common run, task, architecture, candidate and evaluation identifiers.

Do not invent model spans when the SDK does not expose the required events. Distinguish event-derived observations from directly measured provider calls.

Default cloud telemetry to metadata-only capture. Do not export source code, prompts, credentials, raw command output, reference implementations or private evaluation material.

Keep the local evidence authoritative even if cloud export fails.

I want to demonstrate this project through Foundry trace waterfalls, comparative dashboards, acceptance evidence and engineering insights rather than notebook cell outputs alone.

## 8. Benchmark and workload constraints
Upstream benchmark:

[https://github.com/sankaHQ/bench](https://github.com/sankaHQ/bench)

Pinned upstream revision:

`80c119fea59bc3993881e52c83ecdd9773095663`

Frozen pilot:

Task | Role | Capability

drf-fastapi-001 | Development | CRUD and validation

drf-fastapi-002 | Held-out | Authentication and permissions

drf-fastapi-004 | Held-out | Transactions, signals and audit consistency
Use ONLY `drf-fastapi-001` while developing notebooks 21–23.

Do not inspect, tune against or execute held-out workloads until the capability-optimized architectures and experiment configurations are frozen.

The public benchmark is not proof of model-training isolation. Describe this limitation appropriately.

Preserve original Django models, ORM, database schema, migrations and source regression tests.

The target must implement native FastAPI routes rather than delegating requests to DRF or Django's request-serving machinery.

Only the independent Sanka evaluator establishes final acceptance.

The eight hard gates are:

- Source qualification
- Regression tests
- Target boot
- Native framework compliance
- Behavioral parity
- Database parity
- Side-effect parity
- Determinism
Do not expose the independent evaluator, grading scenarios, reference solutions or acceptance feedback to the agent during generation.

Provide equivalent source-derived development testing capabilities to each optimized architecture.

## 9. Technology and environment
My primary development environment:

- Windows and PowerShell
- VS Code
- Python 3.12
- uv
- Jupyter notebooks
- WSL2 Ubuntu
- Docker Desktop with Linux containers
- Microsoft Foundry
- Azure CLI authentication
- Application Insights and OpenTelemetry
Previously qualified SDK versions:

```
agent-framework-core==1.26.0
agent-framework-foundry==1.16.2
microsoft-copilot-sdk==2.0.5
```
Previously qualified Copilot native runtime:

```
1.0.118
```
Previously used Foundry deployment:

```
claude-opus-5-5
```
Verify current installed versions and actual APIs before implementation.

Consult official documentation, SDK source code and installed signatures where necessary. Do not invent SDK APIs or silently rely on features from newer versions.

If a dependency upgrade is required:

1. Explain why.
2. Identify the specific capability it enables.
3. Check compatibility with the existing repository.
4. Preserve reproducibility.
5. Avoid upgrading unrelated dependencies.
Use the approved Microsoft package feed where needed. Do not disable TLS or bypass corporate security controls.

## 10. Security and execution isolation
We have explicitly decided to defer Azure infrastructure migration, custom Azure Container Apps session pools and cloud benchmarking workers until after the initial capability comparison.

For notebooks 21–23:

- Use local Docker-based isolation for untrusted coding and test execution.
- Design a small replaceable sandbox interface so Azure session pools can be introduced later.
- Do not grant native coding tools unrestricted workstation access.
- Do not mount the Docker socket, host home directory, Azure CLI configuration, credentials or full harness repository into the coding sandbox.
- Do not expose evaluator code, reference solutions or held-out workloads.
- Use a nonprivileged container with resource limits, appropriate capabilities and network restrictions.
- Provide preinstalled development dependencies.
- Preserve original source and regression tests.
- Audit all exported files before admitting a candidate.
- Reject path traversal, symlinks, unexpected files and original-source tampering.
- Stop all external writers before exporting and freezing a candidate.
A restricted working directory and SDK permission callbacks are defense in depth, not sufficient OS-level isolation.

### Foundry inference access
Investigate how the Copilot SDK runtime can retain Foundry inference access while native shell tools remain isolated.

A possible design is a trusted host-side inference broker that:

- Owns Azure credentials outside the sandbox.
- Allows only the approved Foundry model endpoint.
- Does not expose a general-purpose network proxy.
- Enforces request and concurrency limits.
- Supports the required Anthropic Messages protocol and streaming behavior.
- Captures sanitized provider usage metadata where available.
Assess the simplest secure implementation supported by the actual SDK.

Do not assume this broker design is already implemented or validated.

If a secure integration cannot be established with the pinned SDK, explain the blocker and propose alternatives before enabling native terminal execution.

Do not silently weaken the isolation policy to make a demo work.

## 11. Notebook 21 — Copilot-native coding agent

### Research question
How much engineering and execution value does Copilot SDK's native coding harness provide over the controlled four-tool implementation from Notebook 18?

Implement the strongest practical Copilot-native migration agent supported by the current SDK.

Investigate and exercise:

- Native repository discovery.
- Search and file navigation.
- Native file creation and editing.
- Terminal execution inside the sandbox.
- Source-derived development tests.
- Test-driven diagnosis and repair.
- Native agent reasoning and tool loops.
- Session lifecycle.
- Permission and event hooks.
- Native context management.
- Usage and performance telemetry.
Do not recreate capabilities that Copilot SDK already provides unless a security or experimental constraint requires it.

The agent should be able to explore, implement, execute, observe test failures and autonomously repair the migration.

Qualify the sandbox and native-tool availability without paid inference first.

Then execute one live development migration and independently grade its frozen output using the shared Sanka evaluator.

Use the established Foundry observability bridge.

Report:

- Which native capabilities were exercised.
- Tool trajectory and development test results.
- Generation status and independent acceptance.
- Usage, latency and retries.
- Sandbox policy and denied actions.
- Custom engineering code required.
- Differences from Notebook 18.
- Limitations and remaining unknowns.

## 12. Notebook 22 — MAF-native migration workflow

### Research question
What does MAF provide beyond a single agent with function tools, particularly for enterprise orchestration, reliability and control?

Build a practical MAF-native migration workflow.

Investigate and exercise relevant native capabilities:

- Workflow executors and explicit transitions.
- Typed stage inputs and outputs.
- Conditional routing.
- State management.
- Checkpointing.
- Interruption and recovery.
- Middleware.
- Centralized execution policy.
- Model and tool instrumentation.
- Human approval for meaningful risk boundaries, where appropriate.
Provide repository search, editing and equivalent sandboxed development testing capabilities.

A possible workflow is:

```
Analyze source
    ↓
Plan migration
    ↓
Implement
    ↓
Execute development tests
    ↓
Diagnose and repair if required
    ↓
Freeze candidate
    ↓
Independent evaluation
```
Use native MAF workflow APIs rather than manually reproducing workflow capabilities in ordinary Python orchestration.

However, do not add unnecessary agents or stages merely to showcase framework features.

Every additional stage should have a clear engineering purpose.

Include at least one inexpensive recovery or checkpoint validation experiment, using mocks where appropriate, before claiming durable execution works.

Compare the optimized MAF implementation with Notebook 17.

## 13. Notebook 23 — Capability-optimized hybrid

### Research question
Can combining MAF's orchestration and reliability capabilities with Copilot's native coding capabilities produce a better enterprise migration system than either framework alone?

Reuse the working implementations from notebooks 21 and 22.

Proposed division of responsibility:

### MAF orchestration layer

- Workflow state and transitions.
- Planning and task decomposition where useful.
- Policy enforcement.
- Execution budgets.
- Checkpoints.
- Recovery.
- Review and conditional routing.

### Copilot execution layer

- Repository exploration.
- Native editing.
- Terminal execution.
- Development testing.
- Autonomous diagnosis and repair.

### Shared harness

- Artifact auditing.
- Candidate freezing.
- Independent acceptance.
- Telemetry.
- Evaluation retries.
- AI economics.
Do not duplicate planning, review or repair unnecessarily across both frameworks.

Test whether an explicit MAF workflow can delegate an entire coding task to Copilot and resume orchestration using structured execution evidence.

Avoid an architecture where MAF micromanages every Copilot tool call.

Compare this implementation with the simpler hybrid from Notebook 19.

## 14. Fair experimental conditions
Use a common experiment policy across architectures:

Dimension | Requirement

Model | Same fixed Foundry deployment

Workload | Same frozen starting repository

Reasoning effort | Align where supported and document differences

Generation budget | 900-second nominal overall budget

Development testing | Equivalent source-derived capabilities

Security | Equivalent trust boundaries

Candidate contract | Same

Independent evaluator | Same pinned Sanka evaluator

Evaluation timeouts | Common policy

Evidence | Same standardized run records
The hybrid must include its planning, implementation, review and revision within its overall generation budget.

Do not treat the existing 40 controlled-tool attempt limit as automatically equivalent to 40 native coding operations.

Record native tool counts and their scope explicitly. Enforce appropriate operational limits without artificially crippling framework capabilities.

Equal execution time does not imply equal compute consumption.

Record all material configuration differences and experimental confounders.

## 15. Measurement and AI economics
For every experiment, capture:

### Quality

- Independent acceptance.
- Individual hard-gate results.
- Development test outcomes.
- Failure categories.
- Repair outcomes.

### Performance

- Generation wall time.
- Model and tool latency where observable.
- Stage timings.
- Test execution time.
- Evaluator time.
- Startup and recovery overhead.

### Reliability

- Execution termination reasons.
- Timeouts.
- Retries.
- Checkpoint and recovery behavior.
- Lost or repeated work.
- Infrastructure errors.

### Security

- Allowed and denied tool actions.
- Workspace integrity.
- Original-source preservation.
- Sandbox configuration.
- Unauthorized operation attempts.

### Economics

- Reported input and output tokens.
- Cache-read and cache-write tokens.
- Reasoning tokens where available.
- Usage observation scope and coverage.
- Provider-side reconciliation where feasible.
- Estimated model cost only when accounting semantics and rates are established.
- Cost per independently accepted migration, including failed generation attempts.
Unknown costs must remain unknown rather than zero.

Do not double-count SDK aggregates and provider-level usage observations.

### Developer experience

- Framework-specific versus custom infrastructure.
- Amount and complexity of custom code.
- Configuration and integration effort.
- Debugging difficulty.
- Maintainability.
- Operational burden.
Developer experience is an important outcome, not an afterthought.

A specialized framework that eliminates substantial custom engineering may deliver meaningful value even if its inference consumption is higher.

## 16. Development workflow and deliverables
Keep this journey incremental.

For each notebook:

1. Inspect the current implementation and relevant SDK capabilities.
2. Propose a concise architecture and explain important tradeoffs.
3. Identify assumptions, compatibility risks and security constraints.
4. Implement the smallest complete version.
5. Reuse the existing shared harness.
6. Add focused deterministic tests.
7. Validate the implementation without model calls wherever possible.
8. Provide a clear notebook walkthrough.
9. Execute live inference only when explicitly enabled.
10. Preserve execution and evaluation evidence.
11. Summarize observations, limitations and next experiments.
Keep notebooks instructional and readable. Extract reusable infrastructure into Python modules when appropriate.

Use comments and markdown to explain why we are doing something, not merely what the code does.

Retain the existing repository organization. Keep Sanka-specific implementation in the Sanka lane.

Avoid large refactors of already working components.

Default live execution switches to False. Use unique generation and evaluation attempt identifiers.

Never claim successful live execution, security qualification or cloud integration unless it was actually demonstrated.

## 17. Subsequent roadmap

Notebook | Objective

21 | Copilot-native coding agent

22 | MAF-native migration workflow

23 | Capability-optimized hybrid

24 | Frozen held-out comparative benchmarking

25 | Security, reliability and recovery evaluation

26 | Azure infrastructure, session pools, parallel execution and production operationalization
We will consider Azure Container Apps custom session pools and cloud-based benchmarking after establishing our initial local capability comparison.

Design for that future migration, but do not provision unnecessary Azure infrastructure now.