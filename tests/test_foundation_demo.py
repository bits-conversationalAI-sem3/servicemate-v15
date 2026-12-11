from datetime import date
import pytest
from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.foundation_demo import resident_dues
from servicemate.rules.engine import RuleResolver


def test_resident_dues_scoped(tmp_path):
    conn=init_db(tmp_path/'a.db'); seed(conn)
    assert [x['due_id'] for x in resident_dues(conn,'R-101')]==['D-001','D-002']
    assert [x['due_id'] for x in resident_dues(conn,'R-102')]==['D-003']
    with pytest.raises(ValueError): resident_dues(conn,'R-999')
    conn.close()


def test_session_rule_boundary(tmp_path):
    conn=init_db(tmp_path/'a.db'); seed(conn); r=RuleResolver(conn)
    assert r.resolve('clubhouse.cancellation_fee',date(2026,10,31)).payload['pct']==25
    assert r.resolve('clubhouse.cancellation_fee',date(2026,11,1)).payload['pct']==50
    conn.close()
