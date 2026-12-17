import json
import asyncio
from pathlib import Path
import pytest
pytest.importorskip('opentelemetry.sdk.trace')
from sanka_harness.observability import Observability, AGENTS, safe_usage
from sanka_harness.contracts import GATES

@pytest.fixture
def obs():
    o=Observability()
    yield o
    o.close()

def test_parent_child_and_agent_identity(obs):
    with obs.root(run_id='run-1',task_id='drf-fastapi-001',architecture='copilot-native') as root:
        with obs.step('migration.tool',operation_name='edit'): pass
    a,b=obs.rows()
    assert a['parent_id']==b['span_id'] and a['trace_id']==b['trace_id']
    assert b['attributes']['gen_ai.agent.id']==AGENTS['copilot-native']
    assert b['attributes']['gen_ai.operation.name']=='invoke_agent'

def test_sensitive_exception_not_exported(obs):
    with pytest.raises(RuntimeError):
        with obs.root(run_id='run-1',task_id='drf-fastapi-001',architecture='maf'):
            with obs.step('migration.tool',operation_name='SECRET-COMMAND'):
                raise RuntimeError('secret credential test')
    rows=obs.rows()
    assert 'secret credential test' not in json.dumps(rows)
    assert 'SECRET-COMMAND' not in json.dumps(rows)
    assert all(not s.events for s in obs.spans())
    assert all(s.attributes['error.type']=='RuntimeError' for s in obs.spans())

def test_result_allowlist_unknown_cost_and_gates(obs):
    with obs.root(run_id='run-1',task_id='drf-fastapi-001',architecture='maf') as s:
        obs.result(s,{'acceptance':'PASS','estimated_model_usd':None,'hard_gates':dict.fromkeys(GATES,True),
                      'prompt':'SECRET','usage':{'reported_totals':{'input_tokens':100,'output_tokens':20,'cache_read_tokens':None},'coverage_confirmed':False}})
    a=obs.rows()[0]['attributes']
    assert a['migration.acceptance']=='PASS' and a['migration.gate.native_target'] is True
    assert 'migration.estimated_model_usd' not in a and 'migration.reported.cache_read_tokens' not in a
    assert 'SECRET' not in str(a) and a['migration.reported.input_tokens']==100

def test_history_not_live_and_no_paths(obs,tmp_path):
    (tmp_path/'tool-log.json').write_text(json.dumps([{'utc':'2026-12-15T01:00:00+00:00','operation':'read','path':'SECRET','status':'OK'}, {'utc':'2026-12-15T01:00:05+00:00','operation':'write','content':'SECRET','status':'OK'}]))
    obs.history({'run_id':'run-1','task_id':'drf-fastapi-001','architecture':'maf','run_dir':str(tmp_path),'acceptance':'PASS','agent_seconds':328.6})
    s=obs.spans()[0]
    assert s.name=='migration.historical' and 'gen_ai.operation.name' not in s.attributes
    assert s.attributes['migration.trace_kind']=='historical'
    assert s.events[1].attributes['migration.relative_seconds']==5
    assert 'SECRET' not in str(s.events[0].attributes) + str(s.events[1].attributes)

def test_journal_rejects_arbitrary_event_fields(obs,tmp_path):
    p=tmp_path/'events.jsonl'; p.write_text(json.dumps({'event':'tool.attempt','operation':'read','status':'OK','path':'secret.py','elapsed_seconds':2})+'\n'+json.dumps({'event':'secret prompt','text':'bad'})+'\n')
    with obs.root(run_id='run-1',task_id='drf-fastapi-001',architecture='maf') as s:
        assert obs.journal(s,p)==1
    event=obs.spans()[0].events[0]
    assert event.name=='tool.attempt' and event.attributes['migration.operation']=='read'
    assert 'secret.py' not in str(event.attributes)

def test_safe_usage():
    assert safe_usage({'input_tokens':True,'output_tokens':20,'cache_read_tokens':-1,'reasoning_tokens':None})=={'migration.reported.output_tokens':20}


def test_native_journal_keeps_usage_and_counts_separate_from_content(obs, tmp_path):
    p = tmp_path / 'events.jsonl'
    rows = [
        {'event': 'copilot.tool_finished', 'operation': 'terminal', 'status': 'OK',
         'command': 'private command', 'seconds': 1},
        {'event': 'copilot.provider_usage', 'input_tokens': 8, 'cache_creation_input_tokens': 3,
         'stream_complete': False, 'response': 'private response'},
        {'event': 'copilot.native_counts', 'terminal': 1, 'user_path': 'private path'},
        {'event': 'copilot.development_finished', 'check_code': 'legacy_modules',
         'status': 'ERROR', 'seconds': 2, 'output': 'private source'},
        {'event': 'copilot.development_repair', 'attempt': 1, 'prompt': 'private prompt'},
    ]
    p.write_text('\n'.join(map(json.dumps, rows)), encoding='utf-8')
    with obs.root(run_id='run-native', task_id='drf-fastapi-001', architecture='copilot-native') as span:
        assert obs.journal(span, p) == 5
    result = obs.spans()[0]
    assert result.attributes['gen_ai.agent.id'] == 'sanka-copilot-native'
    assert result.events[1].attributes['migration.reported.cache_write_tokens'] == 3
    assert result.events[1].attributes['migration.stream_complete'] is False
    assert result.events[2].attributes['migration.native_count.terminal'] == 1
    assert result.events[3].attributes['migration.check_code'] == 'legacy_modules'
    assert result.events[3].attributes['migration.duration_seconds'] == 2
    assert result.events[4].attributes['migration.repair_attempt'] == 1
    assert 'private' not in repr([event.attributes for event in result.events])
