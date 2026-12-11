"""Demonstrate a startup guard using disposable, synthetic data only."""
from pathlib import Path
from tempfile import TemporaryDirectory

from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.rules.engine import RuleResolver, RuleTimelineError


def main() -> int:
    rule_id = "clubhouse.cancellation_fee"
    with TemporaryDirectory() as tmp:
        conn = init_db(Path(tmp) / "demo.db")
        try:
            seed(conn)
            resolver = RuleResolver(conn)
            resolver.assert_healthy()
            print("Healthy catalogue: startup validation PASSED")
            deleted = conn.execute(
                "DELETE FROM rule_version WHERE rule_id = ?", (rule_id,)
            ).rowcount
            conn.commit()
            print(f"Fault injection: deleted {deleted} versions of {rule_id}")
            try:
                resolver.assert_healthy()
            except RuleTimelineError as error:
                print(f"Startup REJECTED: {error}")
                print("PASS: incomplete policy catalogue rejected before request handling")
                return 0
            print("FAIL: incomplete policy catalogue incorrectly accepted")
            return 1
        finally:
            conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
