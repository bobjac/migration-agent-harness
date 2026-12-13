"""Inject notebook 17 policy and notebook 18 interpretation into a remote build checker."""
import asyncio
import hashlib
import time
import tempfile
import shutil
from pathlib import Path
from .azure_sessions import snapshot
from ..benchmarking.persistence import atomic_json
from ..observability.telemetry import measured


class RemoteBuildChecker:
    def __init__(self, workspace, evidence, trace, executor, policy, interpret, gate, baseline, tracer, max_checks=5):
        self.workspace, self.evidence, self.trace = Path(workspace), Path(evidence), trace
        self.executor,self.policy,self.interpret,self.gate,self.baseline = executor,policy,interpret,gate,baseline
        self.tracer,self.max_checks,self.used = tracer,max_checks,0
        self.lock = asyncio.Lock()
        self.inconclusive = False

    def evaluate(self, workspace, evidence):
        evidence.mkdir(parents=True,exist_ok=False)
        ok,reason,changed = self.policy(workspace)
        if not ok:
            return {'status':'FAIL','reason':'workspace_policy','detail':reason,'changed':changed,'seconds':0.0}
        with tempfile.TemporaryDirectory(prefix="mb19-check-") as tmp:
            stage = Path(tmp)/"repo"
            shutil.copytree(workspace,stage,symlinks=True)
            return self._evaluate_snapshot(stage,evidence)

    def _evaluate_snapshot(self, workspace, evidence):
        ok,reason,changed = self.policy(workspace)
        if not ok:
            return {"status":"FAIL","reason":"workspace_policy","detail":reason,"changed":changed,"seconds":0.0}
        raw,files = snapshot(workspace)
        checksum = hashlib.sha256(raw).hexdigest()
        # Preserve candidate before transport; useful even if evaluation crashes.
        (evidence/'candidate.zip').write_bytes(raw)
        atomic_json(evidence/'snapshot.json',{'archive_sha256':checksum,'file_hashes':files})
        out = self.executor.execute(workspace,17)
        atomic_json(evidence/'remote.json',out)
        if out['archive_sha256'] != checksum or out['file_hashes'] != files:
            return {'status':'ERROR','reason':'snapshot_changed','seconds':out['elapsed_seconds']}
        verdict = self.gate(self.interpret(out,17,evidence,changed),self.baseline)
        verdict['session_stop'] = out.get('session_stop','unknown')
        verdict['archive_sha256'] = checksum
        atomic_json(evidence/'verdict.json',verdict)
        return verdict

    async def check(self):
        async with self.lock:
            if self.inconclusive:
                return {'status':'DENIED','reason':'previous_infrastructure_error'}
            if self.used >= self.max_checks:
                return {'status':'DENIED','reason':'build_budget_exhausted'}
            self.used += 1
            record = {'attempt':self.used}
            self.trace['calls'].append(record)
            start=time.monotonic()
            folder=self.evidence/f'check-{self.used}'
            with measured(self.tracer,'migration.remote.development_check',{'check.attempt':self.used}) as span:
                worker=asyncio.create_task(asyncio.to_thread(self.evaluate,self.workspace,folder))
                try:
                    verdict=await asyncio.shield(worker)
                except asyncio.CancelledError:
                    try: await worker
                    finally: raise
                except Exception as exc:
                    verdict={'status':'ERROR','reason':type(exc).__name__}
                record.update({k:v for k,v in verdict.items() if k not in ('output','test_report','class_versions')})
                record['elapsed_seconds']=round(time.monotonic()-start,3)
                span.set_attribute('evaluation.acceptance',verdict['status'])
                span.set_attribute('evaluation.reason',verdict['reason'])
                self.inconclusive=verdict['status']=='ERROR'
            log = folder/'maven.log'
            text=log.read_text(encoding='utf-8',errors='replace') if log.is_file() and verdict['status']=='FAIL' else ''
            lines=[line for line in text.splitlines() if '[ERROR]' in line or 'Caused by:' in line]
            return {'status':verdict['status'],'reason':verdict['reason'],'policy_detail':verdict.get('detail'),
                    'feedback':('\n'.join(lines) or text)[-4500:], 'tests':verdict.get('test_report',{}).get('tests'),
                    'bytecode_versions':sorted(set(verdict.get('class_versions',{}).values()))}
