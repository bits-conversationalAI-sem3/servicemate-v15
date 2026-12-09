from datetime import date
import servicemate.tools.clubhouse
import servicemate.tools.service
from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.rules.engine import RuleResolver
from servicemate.react import run_react, ScriptedPlanner, Status
from servicemate.llm.schemas import Intent
from servicemate.tools.registry import SessionContext, call


def test_react_clash_requires_new_confirmation(tmp_path):
    conn=init_db(tmp_path/'b.db');seed(conn)
    ctx=SessionContext(conn,RuleResolver(conn),'R-101',date(2026,11,5),'b')
    slots={'date':'2026-11-20','time':'17:00'}; planner=ScriptedPlanner()
    out=run_react(Intent.BOOK_CLUBHOUSE,slots,ctx,planner)
    assert out.status is Status.NEEDS_CONFIRMATION
    assert conn.execute('SELECT COUNT(*) FROM booking').fetchone()[0]==0
    assert call(out.pending.tool,out.pending.args,ctx,confirmed=True).committed
    clash=run_react(Intent.BOOK_CLUBHOUSE,slots,ctx,planner)
    assert clash.status is Status.NEEDS_DETAIL and '10:00' in clash.message
    alt=run_react(Intent.BOOK_CLUBHOUSE,{**slots,'time':'10:00'},ctx,planner)
    assert alt.status is Status.NEEDS_CONFIRMATION
    assert conn.execute('SELECT COUNT(*) FROM booking').fetchone()[0]==1
    conn.close()
