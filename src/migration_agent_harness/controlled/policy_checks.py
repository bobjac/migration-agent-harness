"""Policy-aware development checks. Diagnostics never authorize execution."""
import asyncio
import difflib
import hashlib
import json
import re
import stat
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from collections import Counter

from .repository import (NS, tag, xml_shape, is_link, restore_zip, pom_policy,
                         compiler_pom_policy, APPROVED_NEW_DEPENDENCIES,
                         APPROVED_JERSEY_VERSIONS, COMPILER_VERSION, SUREFIRE_VERSION)
from ..evaluation.azure_sessions import snapshot
from ..evaluation.remote_checks import RemoteBuildChecker
from ..benchmarking.persistence import atomic_json
from ..observability.telemetry import measured


def pom_diagnostics(text, original):
    """Compare protected XML by semantic keys; approved changes are not violations.

    Diagnostics are explanatory only: original pom_policy remains authoritative.
    Unknown/ordering/structural differences fall back to a conservative message.
    No candidate-provided text is used as a repair instruction.
    """
    if pom_policy(text, original):
        return []
    out=[]
    def add(code,path,repair):
        out.append({'code':code,'path':path,'repair':repair})
    if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b',text,re.I):
        return [{'code':'UNSAFE_XML','path':'/project','repair':'Remove DTD/entity declarations.'}]
    try:
        a,b=ET.fromstring(original),ET.fromstring(text)
    except ET.ParseError:
        return [{'code':'INVALID_XML','path':'/project','repair':'Restore well-formed Maven XML.'}]
    def local(node):return node.tag.split('}')[-1]
    def key(node):
        name=local(node)
        if name in ('dependency','plugin','exclusion'):
            group=node.findtext('m:groupId',default='',namespaces=NS)
            artifact=node.findtext('m:artifactId',default='',namespaces=NS)
            if name=='plugin' and not group:group='org.apache.maven.plugins'
            return (name,group,artifact)
        return (name,)
    def label(k):
        # Identifiers from XML are data; restrict displayed characters and size.
        return '/'.join(re.sub(r'[^A-Za-z0-9_.:-]','?',x)[:100] for x in k)
    def allowed_new(node,path):
        k=key(node)
        if path=='/project/dependencies' and len(k)==3 and k[0]=='dependency' and k[1:] in APPROVED_NEW_DEPENDENCIES:
            expected={tag('groupId'):k[1],tag('artifactId'):k[2],tag('version'):APPROVED_NEW_DEPENDENCIES[k[1:]]}
            return len(node)==3 and not node.attrib and not (node.text or '').strip() and all(not c.attrib and not len(c) for c in node) and {c.tag:(c.text or '').strip() for c in node}==expected
        if path=='/project/build/plugins' and k==('plugin','org.apache.maven.plugins','maven-surefire-plugin'):
            fields={local(c):(c.text or '').strip() for c in node}
            return not node.attrib and all(not c.attrib and not len(c) for c in node) and len(fields)==len(node) and set(fields)<={'groupId','artifactId','version'} and fields.get('version')==SUREFIRE_VERSION
        return False
    def compare(old,new,path):
        if old.tag!=new.tag or old.attrib!=new.attrib:
            add('PROTECTED_XML_SHAPE_CHANGED',path,'Restore original element name, namespace and attributes.')
        if (old.text or '').strip()!=(new.text or '').strip():
            if not (path.endswith('/dependency/org.glassfish.jersey.core/jersey-common/version') and path.startswith('/project/dependencyManagement/') and (new.text or '').strip() in APPROVED_JERSEY_VERSIONS):
                add('PROTECTED_VALUE_CHANGED',path,'Restore original value from pinned POM.')
        oldkeys=Counter(key(c) for c in old);newkeys=Counter(key(c) for c in new)
        if any(v>1 for v in oldkeys.values()) or any(v>1 for v in newkeys.values()):
            if xml_shape(old)!=xml_shape(new):add('AMBIGUOUS_OR_DUPLICATE_ELEMENTS',path,'Restore original element multiplicities and ordering; remove duplicates.')
            return
        om={key(c):c for c in old};nm={key(c):c for c in new}
        for k in om.keys()-nm.keys():
            add('PROTECTED_ELEMENT_REMOVED',path+'/'+label(k),'Restore this original element exactly, including its children.')
        for k in nm.keys()-om.keys():
            if not allowed_new(nm[k],path):add('UNAPPROVED_ELEMENT_ADDED',path+'/'+label(k),'Remove this addition or use an exactly approved dependency/plugin configuration.')
        for k in om.keys()&nm.keys():
            p=path+'/'+label(k)
            if p=='/project/build/plugins/plugin/org.apache.maven.plugins/maven-compiler-plugin':
                # Compiler configuration changes are evaluated by the original authoritative validator.
                # Diagnose its subtree in isolation against a copy of the original POM.
                probe=ET.fromstring(original);ps=probe.find('m:build/m:plugins',NS)
                prev=next(x for x in ps if key(x)==k);idx=list(ps).index(prev);ps.remove(prev);ps.insert(idx,nm[k])
                if not compiler_pom_policy(ET.tostring(probe,encoding='unicode'),original):
                    add('UNAPPROVED_COMPILER_CONFIGURATION',p,'Use only approved compiler versions and source/target/release/encoding options; restore unrelated settings.')
                continue
            compare(om[k],nm[k],p)
    compare(a,b,'/project')
    if not out:add('POM_STRUCTURE_NOT_APPROVED','/project','Restore original ordering, nesting and unrelated settings. Only the explicitly approved changes are allowed.')
    return sorted(out,key=lambda x:(x['path'],x['code']))[:30]


def safe_snapshot(workspace):
    """Bounded regular-file snapshot; validate archive paths before any evaluation."""
    workspace=Path(workspace)
    if is_link(workspace) or not workspace.is_dir():raise ValueError('Unsafe workspace root')
    total=count=0
    for p in workspace.rglob('*'):
        count+=1
        if count>500 or is_link(p):raise ValueError('Unsafe or excessive workspace entries')
        mode=p.stat().st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):raise ValueError('Nonregular workspace entry')
        if stat.S_ISREG(mode):
            total+=p.stat().st_size
            if total>5_000_000:raise ValueError('Workspace size limit exceeded')
    return snapshot(workspace)


class PolicyAwareChecker(RemoteBuildChecker):
    """Static rejects and remote builds use separate counters; no policy bypass.

    Repeated equivalent violations suppress further invalid checks in the same
    native turn. A corrected candidate may still build. No SDK cancellation is
    claimed. Total rejection budget persists across turns.
    """
    def __init__(self,*args,original_pom,max_policy_rejections=5,repeated_limit=2,**kwargs):
        super().__init__(*args,**kwargs)
        self.original_pom=original_pom
        self.max_policy_rejections=max_policy_rejections
        self.repeated_limit=repeated_limit
        self.policy_rejections=0;self.invocations=0;self.streak=0;self.last_signature=None
        self.trace.setdefault('policy_denials',[])

    def begin_turn(self):
        self.streak=0;self.last_signature=None

    def diagnostics(self, stage, reason, changed):
        if changed==['pom.xml'] or ('pom.xml' in changed and all(k=='pom.xml' or k.startswith('src/main/java/') for k in changed)):
            try:
                text=(stage/'pom.xml').read_text(encoding='utf-8')
                if reason=='POM outside approved build/dependency policy':
                    return pom_diagnostics(text,self.original_pom)
            except (OSError,UnicodeError):pass
        return [{'code':'WORKSPACE_POLICY','path':'/workspace','repair':'Restore protected files and remove unauthorized changes. Only existing production Java and approved POM changes are permitted.'}]

    def _inspect_and_build(self,folder):
        folder.mkdir(parents=True,exist_ok=False)
        before_used=self.used
        try:
            raw,files=safe_snapshot(self.workspace)
            fp=hashlib.sha256(raw).hexdigest()
            with tempfile.TemporaryDirectory(prefix='mb19b-v2-') as tmp:
                stage=Path(tmp)/'repo';restore_zip(raw,stage,expected_sha256=fp)
                # Same immutable staged bytes are used for policy and execution.
                (folder/'candidate.zip').write_bytes(raw)
                atomic_json(folder/'snapshot.json',{'archive_sha256':fp,'file_hashes':files})
                pom=(stage/'pom.xml').read_text(encoding='utf-8',errors='replace')
                diff=''.join(difflib.unified_diff(self.original_pom.splitlines(True),pom.splitlines(True),fromfile='original/pom.xml',tofile='candidate/pom.xml'))
                (folder/'pom.diff').write_text(diff,encoding='utf-8')
                ok,reason,changed=self.policy(stage)
                violations=[] if ok else self.diagnostics(stage,reason,changed)
                atomic_json(folder/'policy-verdict.json',{'approved':ok,'reason':reason,'changed':changed,'violations':violations,'archive_sha256':fp})
                if not ok:
                    signature=tuple((v['code'],v['path']) for v in violations)
                    repeated=self.streak>=self.repeated_limit
                    exhausted=self.policy_rejections>=self.max_policy_rejections
                    if exhausted or repeated:
                        return {'status':'DENIED','reason':'policy_budget_exhausted' if exhausted else 'repeated_policy_violations','archive_sha256':fp,'violations':violations,'changed':changed,'remote_build_executed':False}
                    self.policy_rejections+=1
                    self.streak=self.streak+1 if signature==self.last_signature else 1
                    self.last_signature=signature
                    return {'status':'FAIL','reason':'workspace_policy','detail':reason,'changed':changed,'archive_sha256':fp,'violations':violations,'remote_build_executed':False}
                self.streak=0;self.last_signature=None
                if self.used>=self.max_checks:return {'status':'DENIED','reason':'build_budget_exhausted','archive_sha256':fp,'remote_build_executed':False}
                self.used+=1
                verdict=self._evaluate_snapshot(stage,folder)
                return {**verdict,'archive_sha256':fp,'remote_build_executed':True}
        except (ValueError,OSError,UnicodeError) as exc:
            # Do not archive unsafe content or expose arbitrary exception text.
            return {'status':'ERROR','reason':'snapshot_or_evidence_error','error_type':type(exc).__name__,'remote_build_executed':self.used>before_used}

    async def check(self):
        async with self.lock:
            if self.inconclusive:return {'status':'DENIED','reason':'previous_infrastructure_error'}
            # Bound diagnostic storage and tool work even if the native loop ignores denial.
            if self.invocations >= self.max_policy_rejections+self.max_checks+4:
                self.trace['policy_denials'].append({'reason':'total_tool_check_budget_exhausted'})
                return {'status':'DENIED','reason':'total_tool_check_budget_exhausted','remote_build_executed':False}
            self.invocations+=1
            start=time.monotonic();folder=self.evidence/f'check-{self.invocations}'
            with measured(self.tracer,'migration.remote.development_check',{'check.attempt':self.invocations}) as span:
                worker=asyncio.create_task(asyncio.to_thread(self._inspect_and_build,folder))
                try: verdict=await asyncio.shield(worker)
                except asyncio.CancelledError:
                    try: await worker
                    finally:raise
                except Exception as exc:verdict={'status':'ERROR','reason':type(exc).__name__}
                self.inconclusive=verdict['status']=='ERROR'
                record={'attempt':self.invocations,**{k:v for k,v in verdict.items() if k not in ('output','test_report','class_versions')},'elapsed_seconds':round(time.monotonic()-start,3),'policy_rejections':self.policy_rejections,'remote_checks':self.used}
                self.trace['calls'].append(record)
                atomic_json(folder/'verdict.json',verdict)
                span.set_attribute('evaluation.acceptance',verdict['status']);span.set_attribute('evaluation.reason',verdict['reason'])
            log=folder/'maven.log';text=log.read_text(encoding='utf-8',errors='replace') if log.is_file() and verdict['status']=='FAIL' else ''
            lines=[line for line in text.splitlines() if '[ERROR]' in line or 'Caused by:' in line]
            violations=verdict.get('violations',[])
            feedback='\n'.join(f"{v['code']} {v['path']}: {v['repair']}" for v in violations) if violations else ('\n'.join(lines) or text)[-4500:]
            response={'status':verdict['status'],'reason':verdict['reason'],'policy_detail':verdict.get('detail'),'violations':violations,'feedback':feedback[:6000], 'remote_build_executed':verdict.get('remote_build_executed',False),'remaining_policy_rejections':max(0,self.max_policy_rejections-self.policy_rejections),'remaining_remote_builds':max(0,self.max_checks-self.used),'tests':verdict.get('test_report',{}).get('tests'),'bytecode_versions':sorted(set(verdict.get('class_versions',{}).values()))}
            if verdict['status']=='DENIED':self.trace['policy_denials'].append({'attempt':self.invocations,'reason':verdict['reason']})
            atomic_json(folder/'feedback.json',response)
            return response
