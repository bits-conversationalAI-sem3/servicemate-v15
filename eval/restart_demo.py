"""Task 3(d)/4(c): actual fresh-process, multi-date synthetic memory replay."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out',required=True,help='new evidence directory')
    args=p.parse_args(argv)
    out=Path(args.out)
    if out.exists(): p.error('Choose a new output directory')
    out.mkdir(parents=True)
    db=out/'restart.db'; log=out/'restart.jsonl'
    results=[]
    def run(label, session, day, lines):
        cmd=[sys.executable,'-m','servicemate.cli','--provider','stub','--prompt','v2',
             '--resident','R-101','--db',str(db),'--log',str(log),'--session',session,'--date',day]
        proc=subprocess.run(cmd,input='\n'.join(lines+['exit'])+'\n',text=True,capture_output=True,timeout=30)
        (out/(label+'.txt')).write_text('Command: '+' '.join(cmd)+'\nInput:\n'+'\n'.join(lines)+'\nOutput:\n'+proc.stdout+proc.stderr,encoding='utf-8')
        if proc.returncode: raise RuntimeError(f'{label} failed: see transcript')
        return proc.stdout
    def verify(name, condition):
        results.append({'check':name,'passed':bool(condition)})
    a=run('01-consent-pending','A','2026-09-10',['I prefer morning slots','yes','Book the clubhouse on 2026-09-20'])
    with sqlite3.connect(db) as c:
        verify('pending action did not write a booking',c.execute('SELECT COUNT(*) FROM booking').fetchone()[0]==0)
    verify('pending confirmation and consent', 'Shall I' in a and 'Saved your preferred slot' in a)
    b=run('02-resume','A','2026-09-10',['yes'])
    verify('fresh process commits pending booking','Booked.' in b)
    c=run('03-return-update','B','2026-10-12',['what do you remember about me?','I prefer evening slots','yes'])
    verify('recalls morning and accepts changed preference','morning' in c and 'Saved your preferred slot: evening' in c)
    d=run('04-return-forget','C','2026-11-05',['what do you remember about me?','forget my preferred slot'])
    verify('recalls changed fact','preferred slot: evening' in d.lower() or 'preferred_slot: evening' in d.lower() or 'evening' in d.lower())
    e=run('05-return-after-forget','D','2026-11-06',['what do you remember about me?'])
    verify('forgotten preference absent from fresh reply','morning' not in e.lower() and 'evening' not in e.lower())
    with sqlite3.connect(db) as conn:
        verify('exactly one booking persisted',conn.execute('SELECT COUNT(*) FROM booking').fetchone()[0]==1)
        verify('all preference versions deleted',conn.execute('SELECT COUNT(*) FROM memory_fact').fetchone()[0]==0)
        verify('saved state does not retain old preference',not any('morning' in r[0].lower() or 'evening' in r[0].lower() for r in conn.execute('SELECT payload FROM session_state')))
    (out/'checks.json').write_text(json.dumps(results,indent=2)+'\n',encoding='utf-8')
    for r in results: print(('PASS' if r['passed'] else 'FAIL'),r['check'])
    return int(not all(r['passed'] for r in results))

if __name__=='__main__':
    raise SystemExit(main())
