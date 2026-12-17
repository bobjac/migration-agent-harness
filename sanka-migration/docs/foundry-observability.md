# Sanka Foundry observability — 20B

Baseline: harness commit `90b52ad`, existing task 001 and frozen pilot. Additive package; no modifications to 16–20, root dependency lock, acceptance logic, or held-out tasks. The notebook uses **zero model calls**. It emits a synthetic run, optionally a real regrade of an existing candidate, and a local comparison report. Only explicit opt-in sends metadata to Azure.

## 1. Setup

Use the existing Python 3.12 kernel. `opentelemetry-sdk` is required for the local bridge; `azure-monitor-opentelemetry-exporter` is optional for Azure. The Azure SDK exporter supports explicit connection-string configuration and token credentials. Install missing packages into the exact kernel environment using your approved package feed, ideally in a separate environment or with constraints preserving existing SDK versions. For example, in PowerShell from the repository root (adjust the interpreter path to match `sys.executable`):

```powershell
uv pip install --python .venv/Scripts/python.exe --default-index https://packagefeedproxy.microsoft.io/pypi/simple opentelemetry-sdk azure-monitor-opentelemetry-exporter
uv pip check --python .venv/Scripts/python.exe
```

Restart the kernel after installation. Check the pinned MAF and Copilot SDK versions remain unchanged; no root `uv.lock` update is applied by this package. A later `uv sync` can remove ad hoc installs. If the exporter conflicts with existing dependencies, isolate/resolve before proceeding; don't force incompatible dependencies. The notebook prints versions and checks the core SDK pins. Exporter and cloud auth are not validated in the author's environment.

In the Foundry project, use **Manage → Project details → Connected resources** to identify the connected Application Insights resource. If none exists, connect an approved resource first (Azure may charge for ingestion/retention). Copy its connection string into the ignored root `.env` or an environment variable, never a notebook output or Git:

```dotenv
APPLICATIONINSIGHTS_CONNECTION_STRING=<connected resource connection string>
SANKA_TRACE_AUTH=entra
```

Default Entra mode uses `AzureCliCredential` (`az login` in the kernel environment); the ingestion identity needs Monitoring Metrics Publisher on the connected Application Insights resource. Reader/Monitoring Reader is needed to view the data. If your organization explicitly permits connection-string/local ingestion, set `SANKA_TRACE_AUTH=connection-string`; the code never falls back silently. Do not enable local authentication just to work around permissions. Confirm the connection string belongs to your intended approved resource before enabling cloud export.

## 2. Register the external agents (manual, once)

Portal: **Build → Agents → New agent → Link external agent**. Enter a name and the exact OpenTelemetry ID below. Reuse existing matching external registrations rather than creating duplicates. This is registration metadata, not hosting or deployment. Foundry User role is needed. Registration may depend on portal/region availability; App Insights alone still works.

| Name and OpenTelemetry ID | Use |
|---|---|
| `sanka-observability-smoke` | Synthetic smoke trace only |
| `sanka-copilot-native` | Notebook 21 |
| `sanka-maf-native` | Notebook 22 |
| `sanka-hybrid-native` | Notebook 23 |
| `sanka-maf` | Future live controlled baseline |
| `sanka-copilot` | Future live controlled baseline |
| `sanka-hybrid` | Future live controlled baseline |

Register smoke now; register the three native architectures before their live runs. Registration is deliberately manual so no project resources are created from notebook execution and no newer `azure-ai-projects` version is forced into the existing environment. Historical summaries and reevaluations do not emit a fake `invoke_agent` span or use `gen_ai.agent.id`; view them in Application Insights by run ID. The smoke agent ID is separate from real agents.

## 3. Run the notebook

1. Run offline tests and inspect retained run history. `RUN_CLOUD=False` is default. To enable export, set `RUN_CLOUD=True` and confirm the connection string and auth mode. A provider is private to the bridge; no global auto-instrumentation is enabled.
2. Run the synthetic runner smoke. Verify root `invoke_agent sanka-observability-smoke`, children for native-style steps, status `TIMEOUT`, artifact `PRESENT`, acceptance `NOT_EVALUATED`; no inference or real migration. Root events reflect actual mock tool operations. The local report is generated regardless of Azure ingestion.
3. Set `RUN_REEVALUATION=True` to regrade the exact accepted historical MAF candidate, using the shared evaluator. It is a **new evaluation attempt** of an old generation, not a new migration. Check the candidate digest and all eight gates. The `migration.evaluate` span captures real wall duration, evaluation ID and measured phase timings.
4. Optionally set `PUBLISH_HISTORY=True` to export historical summary spans. Default historical summaries are local only. These are publication-time spans, with recorded durations as attributes and relative tool gaps as events; not genuine historical model traces. Repeated publication may create duplicate summaries, so do not use them as a benchmark denominator. Never count the smoke or regrade as a new accepted generation.
5. Flush and check the actual trace in Foundry or Application Insights. Flush completion is not an ingestion acknowledgment. If cloud setup fails, the bridge remains local; if export fails, preserve the local artifacts and review exporter diagnostics (don't share credentials). No automated cloud evaluation jobs or judge calls are created.

## 4. Demonstration in 3–5 minutes

* Start with `demo.html` from the notebook: three retained development attempts and the independently accepted outcome. Explain incomplete Copilot history, different timeouts, and unknown billing.
* Open the smoke agent's **Traces** tab in Foundry. Show `invoke_agent` and nested spans; explain why timeout, artifact and acceptance are separate. Label it synthetic, not a successful migration. Metadata-only content means the UI may show limited conversational detail.
* Open Application Insights **Logs** and use the run-ID query in `foundry-observability.kql`. Show the real Sanka regrade span, digest, evaluation ID, timing attributes and eight gates. This is deterministic evidence, not a Foundry evaluator score.
* For actual Notebook 21+ agents, show the `live` generation trace, drill into model/tool/repair stages when instrumented, then join the independent grade by run ID. If the generation and evaluation run in the same bridge session, the evaluation span links to the generation span context; the run ID works across sessions too.
* Use the aggregate query after collecting several real runs. Ingestion/export is separate from the local ledger; deduplicate and reconcile before using the results for economics. Unknown costs stay unknown.

## 5. Adapter integration contract

```python
from sanka_harness.observability import Observability
# obs = Observability(connection_string=..., credential=...) # trusted host only
# run = prepare_run(..., architecture='copilot-native', ...)
async def adapter(ctx):
    with obs.step('migration.stage', stage_name='execute'):
        # use a live span around an actual known-duration operation only
        # with obs.step('migration.tool', operation_name='terminal'):
        #     await trusted_runtime_operation(...)
        # record SDK usage via ctx.recorder.usage(UsageObservation(...))
        ...
    return AdapterOutcome()
# result = await obs.generate(run, adapter, expected_stages=['execute'])
# grade = obs.evaluate(ENV, TASK, result.candidate, run.root,
#     generation_id=run.run_id, architecture=run.architecture,
#     expected_identity=IDENTITY)
# obs.flush(); obs.close()
```

This is intentionally a manual OTel bridge with an explicit private provider. It does not automatically intercept MAF/Copilot model calls. Notebook 21 must map actual Copilot events (paired start/end IDs) and safe durations to spans; Notebook 22 can explore native MAF instrumentation with the same provider/correlation. Do not attach a second exporter blindly or duplicate spans/usage. Agent `invoke_agent` root is the live generation; independent evaluation is a separate span/trace correlated by `migration.run_id`, optionally an OTel link in the same session. Scope labels distinguish synthetic, historical, regrade and live.

Only bounded metadata fields are exported. The bridge does not export source paths, source content, prompts, responses, shell args, raw exception text, evaluation scenarios, command output, tokens used as credentials, or full provider request bodies. The application identity and resource attributes must also be reviewed; avoid sensitive values in environment-configured OTel resource attributes. The trusted adapter can still deliberately create attributes on spans; review that code. No exporter, credentials, or host mount in the coding sandbox. The current journal event mapper exposes operation categories, status and observed timing, not model internals. The optional cloud exporter has offline storage disabled. Azure SDK logs and external telemetry controls remain environment-dependent.

## 6. What is and is not measured now

Trace attributes (queryable custom dimensions): generation/acceptance status, artifact status, stage/operation, duration, reported token categories when known, known model cost when available, hard gates and evaluation timings. No metric instruments/exporter, no custom Foundry evaluation runs, no provider-level billing reconciliation, no native framework spans automatically emitted yet. KQL summarizes trace properties, not standalone Azure Monitor metrics. Full native traces and real runtime tests start with 21. Foundry evaluators requiring message content need a deliberate reviewed content-capture design; do not use synthetic/historical trace summaries as evaluation inputs.

Microsoft documentation (checked December 2026):
- https://learn.microsoft.com/azure/foundry/agents/how-to/register-external-agent
- https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup
- https://learn.microsoft.com/en-us/python/api/overview/azure/monitor-opentelemetry-exporter-readme
- https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-ingestion-entra-authentication
