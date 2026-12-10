import hashlib
from eval.evidence_manifest import build_manifest
from servicemate.obs.logger import RunLogger

def test_manifest_hash_and_case_count(tmp_path):
    p=tmp_path/'run.jsonl'; RunLogger(p).eval_case(case_id='X',category='synthetic',passed=True)
    before=p.read_bytes(); r=build_manifest(tmp_path)['files'][0]
    assert r['sha256']==hashlib.sha256(before).hexdigest()
    assert r['cases']['passed']==1 and r['events']==1 and r['real_llm_calls']==0
    assert p.read_bytes()==before
