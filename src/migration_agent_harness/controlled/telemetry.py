"""One global provider per kernel; attach one optional exporter, never per run."""
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
import hashlib


def initialize(connection_string=None, credential=None):
    identity = hashlib.sha256(connection_string.encode()).hexdigest() if connection_string else None
    current = trace.get_tracer_provider()
    if getattr(current,'_migration19b_owned',False):
        if getattr(current,'_migration19b_closed',False):
            raise RuntimeError('Provider closed; restart kernel')
        if getattr(current,'_migration19b_config',None) != identity or (connection_string and getattr(current,'_migration19b_credential',None) is not credential):
            raise RuntimeError('Telemetry mode changed; restart kernel')
        return current
    # Refuse to replace a provider installed by another library/notebook.
    if not isinstance(current,trace.ProxyTracerProvider):
        raise RuntimeError('Global provider already initialized; restart kernel')
    kwargs={}
    if connection_string:
        from azure.monitor.opentelemetry.exporter import ApplicationInsightsSampler
        kwargs['sampler']=ApplicationInsightsSampler(1.0)
    p = TracerProvider(resource=Resource.create({'service.name':'migration-agent-harness'}), **kwargs)
    trace.set_tracer_provider(p)
    if trace.get_tracer_provider() is not p:
        p.shutdown()
        raise RuntimeError('Global provider registration failed')
    p._migration19b_owned = True
    p._migration19b_cloud = bool(connection_string)
    p._migration19b_config = identity
    p._migration19b_credential = credential if connection_string else None
    p._migration19b_closed = False
    try:
        if not connection_string:
            p._migration19b_memory=InMemorySpanExporter()
            p.add_span_processor(SimpleSpanProcessor(p._migration19b_memory))
        if connection_string:
            from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter
            p.add_span_processor(BatchSpanProcessor(AzureMonitorTraceExporter(connection_string=connection_string,credential=credential,disable_offline_storage=True)))
    except Exception:
        p.shutdown()
        p._migration19b_closed=True
        raise
    return p


def finish(p):
    if not getattr(p,'_migration19b_owned',False):
        raise RuntimeError('Not our provider')
    if not p._migration19b_closed:
        flushed=p.force_flush(timeout_millis=30000)
        p.shutdown()
        p._migration19b_closed=True
        return flushed
    return None
