"""Real confirmation and ReAct, before natural-language integration."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import servicemate.tools.clubhouse
import servicemate.tools.service
from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.rules.engine import RuleResolver
from servicemate.llm.schemas import Intent
from servicemate.react import run_react, ScriptedPlanner, Status
from servicemate.tools.registry import SessionContext, call
from servicemate.obs.logger import RunLogger


def main():
    with TemporaryDirectory() as tmp:
        conn=init_db(Path(tmp)/'demo.db');seed(conn)
        ctx=SessionContext(conn,RuleResolver(conn),'R-101',date(2026,11,5),'workflow-demo',RunLogger('logs/workflow.jsonl',run_id='workflow-demo'))
        slots={'date':'2026-11-20','time':'17:00'};planner=ScriptedPlanner()
        def count(): return conn.execute('SELECT COUNT(*) FROM booking').fetchone()[0]
        try:
            denied=call('book_clubhouse',slots,ctx)
            print('Unconfirmed write:',denied.ok,'committed:',denied.committed,'rows:',count())
            pending=run_react(Intent.BOOK_CLUBHOUSE,slots,ctx,planner,logger=ctx.logger)
            assert pending.status is Status.NEEDS_CONFIRMATION and count()==0
            print(pending.pending.preview,'| rows:',count())
            if input('Confirm (yes/no): ').strip().lower()!='yes': print('Declined; rows:',count());return
            result=call(pending.pending.tool,pending.pending.args,ctx,confirmed=True)
            print('Commit:',result.committed,'rows:',count());assert result.committed and count()==1
            clash=run_react(Intent.BOOK_CLUBHOUSE,slots,ctx,planner,logger=ctx.logger)
            print('Repeated slot:',clash.status.value,clash.message,'rows:',count())
            assert clash.status is Status.NEEDS_DETAIL and count()==1
            alternative=run_react(Intent.BOOK_CLUBHOUSE,{**slots,'time':'10:00'},ctx,planner,logger=ctx.logger)
            print('Alternative:',alternative.pending.preview,'rows:',count());print('Alternative requires new confirmation.')
        finally: conn.close()

if __name__=='__main__': main()
