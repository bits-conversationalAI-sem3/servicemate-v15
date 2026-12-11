"""Reject incomplete policy catalogs before accepting resident requests."""
import pytest

from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.rules.engine import RuleResolver, RuleTimelineError


@pytest.fixture
def resolver(tmp_path):
    conn = init_db(tmp_path / 'required-rules.db', fresh=True)
    seed(conn)
    try:
        yield RuleResolver(conn)
    finally:
        conn.close()


@pytest.mark.parametrize('rule_id', [
    'clubhouse.cancellation_fee',
    'clubhouse.security_deposit',
    'clubhouse.max_advance_days',
    'clubhouse.base_rent',
    'dues.late_fee_pct',
])
def test_missing_required_rule_rejected_at_startup(resolver, rule_id):
    # Simulate the complete deletion of a mandatory policy, not just a version.
    resolver.conn.execute('DELETE FROM rule_version WHERE rule_id = ?', (rule_id,))
    resolver.conn.commit()
    with pytest.raises(RuleTimelineError, match='missing required rule') as error:
        resolver.assert_healthy()
    assert rule_id in str(error.value)


def test_empty_rule_catalog_rejected_at_startup(resolver):
    resolver.conn.execute('DELETE FROM rule_version')
    resolver.conn.commit()
    problems = resolver.validate_timeline()
    assert len(problems) == 5
    with pytest.raises(RuleTimelineError, match='missing required rule'):
        resolver.assert_healthy()
