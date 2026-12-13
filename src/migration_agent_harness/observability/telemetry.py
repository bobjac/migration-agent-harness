"""Manual, content-free telemetry. Historical records are observations, not reconstructed spans."""
from contextlib import contextmanager
from opentelemetry.trace import Status, StatusCode
from opentelemetry import trace

trace.set_tracer_provider(provider)


def provider(connection_string=None, credential=None):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, ConsoleSpanExporter
    resource = Resource.create({'service.name':'migration-agent-harness'})
    if connection_string:
        from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter, ApplicationInsightsSampler
        p = TracerProvider(resource=resource,sampler=ApplicationInsightsSampler(1.0))
        p.add_span_processor(BatchSpanProcessor(AzureMonitorTraceExporter(connection_string=connection_string,credential=credential)))
    else:
        p = TracerProvider(resource=resource)
        p.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    return p


@contextmanager
def managed_provider(connection_string=None, *, entra=False):
    """Explicit lifetime for exporter and optional Azure CLI token credential."""
    credential=None
    p=None
    try:
        if connection_string and entra:
            from azure.identity import AzureCliCredential
            credential=AzureCliCredential(process_timeout=30)
        p=provider(connection_string,credential)
        yield p
    finally:
        try:
            if p is not None: p.shutdown()
        finally:
            if credential is not None: credential.close()


def usage_summary(trace, input_rate, output_rate):
    usage = trace.get('usage', [])
    valid = lambda n: type(n) is int and n >= 0
    complete = bool(usage) and not trace.get('model_error') and all(valid(u.get('input_tokens')) and valid(u.get('output_tokens')) for u in usage)
    a = sum(u['input_tokens'] for u in usage) if complete else None
    b = sum(u['output_tokens'] for u in usage) if complete else None
    return dict(observed_model_calls=trace.get('model_invocations',0), usage_records=len(usage),
                input_tokens=a, output_tokens=b, estimated_model_usd=(a*input_rate+b*output_rate)/1e6 if complete else None)


def historical(tracer, old, rows, attrs):
    """Record known historical durations as attributes, never backdate invented model timings."""
    with tracer.start_as_current_span('migration.evidence.replay', attributes={**attrs,'experiment.mode':'historical_replay'},record_exception=False,set_status_on_exception=False) as root:
        root.set_attribute('historical.agent_seconds',float(old['agent_seconds']))
        root.set_attribute('historical.model_calls',int(old['trace']['model_invocations']))
        root.set_attribute('historical.local_acceptance',old['acceptance'])
        for key in ('input_tokens','output_tokens','estimated_model_usd'):
            value=old.get(key)
            if type(value) in (int,float): root.set_attribute('historical.'+key,value)
        for call in old['trace']['calls']:
            root.add_event('historical.development_check', {'check.attempt':int(call['attempt']), 'evaluation.acceptance':call['status'],'historical.seconds':float(call.get('seconds',0))})
        for row in rows:
            with tracer.start_as_current_span('migration.evidence.observation', attributes={'historical.candidate':row['problem_id'],'historical.seconds':float(row['elapsed_seconds']), 'evaluation.acceptance':row['acceptance'],'experiment.mode':'historical_replay'},record_exception=False,set_status_on_exception=False):
                pass
        root.set_attribute('evaluation.acceptance',rows[-1]['acceptance'])
        return format(root.get_span_context().trace_id,'032x')


@contextmanager
def measured(tracer, name, attrs):
    """Avoid recording exception text/stack or model/tool payloads."""
    with tracer.start_as_current_span(name, attributes=attrs,record_exception=False,set_status_on_exception=False) as span:
        try:
            yield span
        except BaseException:
            span.set_status(Status(StatusCode.ERROR))
            raise
