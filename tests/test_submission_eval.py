"""Regression tests for the final submission runner and immutable evidence."""
import hashlib
import json
from pathlib import Path
import yaml
import pytest
from eval.run_eval import main, PLAN
from servicemate.obs.logger import read_log


def test_runner_preserves_raw_calls_and_checks_session_date(tmp_path):
    path=tmp_path/'run.jsonl'
    assert main(['--provider','stub','--only','TR-04,RF-04','--log',str(path)]) == 0
    events=read_log(path)
    assert next(e for e in events if e['event']=='run_config')['plan_sha256']==hashlib.sha256(Path(PLAN).read_bytes()).hexdigest()
    assert any(e['event']=='llm_call' for e in events)
    assert any(e['event']=='tool_call' and e['tool']=='cancel_booking' and e['committed'] and e['rule_versions_used']['clubhouse.cancellation_fee']==2 for e in events)
    assert any(e['event']=='turn_timing' for e in events)
    assert all(e['passed'] for e in events if e['event']=='eval_case')
    before=path.read_bytes()
    with pytest.raises(SystemExit): main(['--log',str(path)])
    assert path.read_bytes()==before


def test_runner_exits_nonzero_on_assertion_failure(tmp_path):
    plan=yaml.safe_load(Path(PLAN).read_text())
    case=next(c for c in plan['cases'] if c['id']=='MS-05')
    case['expect']['reply_contains']='IMPOSSIBLE EXPECTATION'
    custom=tmp_path/'plan.yaml';custom.write_text(yaml.safe_dump({'cases':[case]}))
    path=tmp_path/'fail.jsonl'
    assert main(['--plan',str(custom),'--log',str(path)]) == 1
    assert any(e['event']=='eval_case' and not e['passed'] for e in read_log(path))


def test_real_model_missing_fails_without_stub_fallback(tmp_path,monkeypatch):
    from servicemate.llm.client import LLMClient
    monkeypatch.setattr(LLMClient,'available',lambda self: False)
    path=tmp_path/'real.jsonl'
    with pytest.raises(SystemExit): main(['--provider','ollama','--model','qwen2.5:3b','--log',str(path)])
    assert not path.exists()
