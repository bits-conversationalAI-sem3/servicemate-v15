"""Read-only milestone A: synthetic resident dues and session-date policies."""
import argparse
from datetime import date
from tempfile import TemporaryDirectory
from pathlib import Path
from servicemate.data.db import init_db
from servicemate.data.seed_data import seed, RULES
from servicemate.rules.engine import RuleResolver
from servicemate.obs.logger import RunLogger


def resident_dues(conn, resident_id):
    if not conn.execute("SELECT 1 FROM resident WHERE resident_id=?", (resident_id,)).fetchone():
        raise ValueError("Unknown resident")
    return [dict(row) for row in conn.execute("SELECT due_id, amount, due_date, paid_on FROM due WHERE resident_id=? ORDER BY due_id", (resident_id,))]


def main():
    p=argparse.ArgumentParser(); p.add_argument('--date',default='2026-11-01'); p.add_argument('--resident',default='R-101'); p.add_argument('--log',default='logs/foundation.jsonl'); a=p.parse_args()
    with TemporaryDirectory() as tmp:
        conn=init_db(Path(tmp)/'demo.db'); seed(conn)
        try:
            resolver=RuleResolver(conn); resolver.assert_healthy(); day=date.fromisoformat(a.date)
            dues=resident_dues(conn,a.resident); rules=resolver.resolve_many(list(RULES),day)
            print('ServiceMate read-only foundation | session date',day); print('Resident dues:',dues)
            for k,v in rules.items(): print(k,'v'+str(v.version),v.payload)
            RunLogger(a.log,run_id='foundation-demo')._write('foundation_demo',session_date=day.isoformat(),due_count=len(dues),rule_versions={k:v.version for k,v in rules.items()})
        finally: conn.close()

if __name__=='__main__': main()
