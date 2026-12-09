"""Regression tests for defects found in the supplied V15 implementation."""
from datetime import date
from pathlib import Path
import json
import sqlite3
import subprocess
import sys

import pytest
from servicemate.conversation import ConversationManager
from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.llm.client import LLMClient, LLMError, LLMResponse
from servicemate.memory.long_term import LongTermMemory, RecencyRetriever
from servicemate.obs.logger import RunLogger, read_log
from servicemate.tools.registry import call
import servicemate.tools.clubhouse
import servicemate.tools.service

@pytest.fixture
def env(tmp_path):
    conn = init_db(tmp_path / 'test.db', fresh=True)
    seed(conn)
    log = RunLogger(tmp_path / 'events.jsonl')
    def manager(session='S-1', resident='R-101', day=date(2026,11,5), **kwargs):
        return ConversationManager(conn, resident, day, session_id=session,
            client=kwargs.pop('client', LLMClient(provider='stub')), logger=log,
            planner_kind=kwargs.pop('planner_kind','scripted'), **kwargs)
    yield conn, log, manager
    conn.close()


def test_multi_intent_reads_and_mutation(env):
    conn, _, make = env
    m = make()
    r = m.handle('Check my dues and book the clubhouse on 2026-11-20')
    assert 'outstanding' in r.reply and 'Shall I' in r.reply
    assert conn.execute('SELECT COUNT(*) FROM booking').fetchone()[0] == 0
    assert m.handle('yes').committed
    assert conn.execute('SELECT COUNT(*) FROM booking').fetchone()[0] == 1


def test_multi_read(env):
    m = env[2]()
    r = m.handle('What are my dues and is the clubhouse free on 2026-11-20?')
    assert 'outstanding' in r.reply and 'slots are free' in r.reply


def test_missing_date_followup(env):
    m = env[2]()
    assert 'date' in m.handle('Book the clubhouse').reply
    assert '2026-11-20' in m.handle('2026-11-20').reply
    assert m.handle('yes').committed


def test_stale_slots_not_reused(env):
    m = env[2]()
    m.handle('Is the clubhouse free on 2026-11-20?')
    r = m.handle('Book the clubhouse')
    assert 'What date' in r.reply and not m.state.pending_confirmation


def test_unrelated_yes_is_not_confirmation(env):
    m = env[2]()
    m.handle('Book the clubhouse on 2026-11-20')
    assert not m.handle('yes but do not book it').committed
    assert m.state.pending_confirmation
    assert not m.handle('no').committed


def test_resume_rejects_other_resident(env):
    m = env[2]()
    m.handle('Book the clubhouse on 2026-11-20')
    with pytest.raises(ValueError, match='different resident'):
        env[2](resident='R-102')


def test_unknown_resident_rejected(env):
    with pytest.raises(ValueError, match='Unknown resident'):
        env[2](resident='R-999')


def test_preference_consent_and_default(env):
    conn, _, make = env
    m = make()
    r = m.handle('I prefer morning slots')
    assert 'Shall I save morning' in r.reply
    assert conn.execute('SELECT COUNT(*) FROM memory_fact').fetchone()[0] == 0
    m.handle('no')
    assert not m.memory.facts()
    m.handle('I prefer morning slots')
    assert m.handle('yes').committed
    other = make(session='S-2',day=date(2026,11,6))
    assert '10:00' in other.handle('Book the clubhouse on 2026-11-20').reply


def test_forget_clears_old_values_and_session_payload(env):
    conn, _, make = env
    m = make()
    m.handle('I prefer morning slots'); m.handle('yes')
    m.handle('I prefer evening slots'); m.handle('yes')
    m.memory.add_episode('S-1','2026-11-05','I enjoy morning slots')
    n = make(session='S-2')
    assert 'evening' in n.handle('what do you remember about me?').reply
    n.handle('forget my preferred slot')
    assert conn.execute('SELECT COUNT(*) FROM memory_fact').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM memory_episode').fetchone()[0] == 0
    assert all('morning' not in r[0] and 'evening' not in r[0] for r in conn.execute('SELECT payload FROM session_state'))
    assert 'nothing saved' in make(session='S-3').handle('what do you remember about me?').reply


def test_unconsented_not_written(env):
    conn, _, make = env
    make().memory.save_fact('preferred_slot','morning',consented=False)
    assert conn.execute('SELECT COUNT(*) FROM memory_fact').fetchone()[0] == 0


def test_cancel_multiple_bookings_needs_reference(env):
    m = env[2]()
    for day in ['2026-11-20','2026-11-21']:
        m.handle(f'Book the clubhouse on {day}'); m.handle('yes')
    r = m.handle('cancel my booking')
    assert 'Which booking reference' in r.reply
    assert not m.state.pending_confirmation
    assert 'BK-402' in m.handle('BK-402').reply
    assert m.handle('yes').committed
    assert env[0].execute("SELECT status FROM booking WHERE booking_id='BK-401'").fetchone()[0] == 'CONFIRMED'


def test_clash_adapts_to_alternative(env):
    m = env[2]()
    m.handle('Book the clubhouse on 2026-11-20'); m.handle('yes')
    r = m.handle('Book the clubhouse on 2026-11-20')
    assert 'Available times: 10:00' in r.reply
    assert '10:00' in m.handle('10:00').reply
    assert m.handle('yes').committed


def test_duplicate_complaint_not_inserted(env):
    m = env[2]()
    for _ in range(2):
        m.handle('Raise a complaint about the lift'); r=m.handle('yes')
    assert not r.committed and 'already open' in r.reply
    assert env[0].execute('SELECT COUNT(*) FROM complaint').fetchone()[0] == 1


def test_current_policy_follows_session_date(env):
    make=env[2]
    assert '25%' in make(day=date(2026,10,31)).handle('What are the current rules?').reply
    assert '50%' in make(session='S-new',day=date(2026,11,1)).handle('What are the current rules?').reply


def test_confirmation_quote_change_refused(env):
    conn, _, make=env
    m=make(); m.handle('Book the clubhouse on 2026-11-20'); m.handle('yes')
    assert '2000.0' in m.handle('cancel my booking').reply
    conn.execute("UPDATE rule_version SET payload=? WHERE rule_id='clubhouse.cancellation_fee' AND version=2", ('{"pct":60}',));conn.commit()
    assert not m.handle('yes').committed
    assert conn.execute('SELECT status FROM booking').fetchone()[0]=='CONFIRMED'


def test_model_failure_safe_logged(env):
    client=LLMClient(provider='stub')
    def fail(*args,**kwargs): raise LLMError('unavailable')
    client.complete=fail
    r=env[2](client=client).handle('Book the clubhouse on 2026-11-20')
    assert not r.committed and 'unavailable' in r.reply
    assert any(x['event']=='llm_call' and not x['ok'] for x in read_log(env[1].path))


def test_repair_invalid_model_output(env):
    client=LLMClient(provider='stub')
    real=client.complete
    responses=iter(['not json',None])
    def complete(*args,**kwargs):
        v=next(responses)
        return LLMResponse(v,'stub',1,2,0,0,False) if v else real(*args,**kwargs)
    client.complete=complete
    assert 'outstanding' in env[2](client=client).handle('What are my dues?').reply
    events=read_log(env[1].path)
    assert any(x['event']=='validation' and x['repaired'] and x['ok'] for x in events)


def test_gate_rejections_logged_and_private(env):
    m=env[2]()
    r=call('raise_complaint',{'description':'My name is Secret Name','category':'lift'},m.ctx)
    assert not r.ok
    data=env[1].path.read_text()
    assert 'Secret Name' not in data and 'CONFIRMATION_REQUIRED' in data


def test_actual_process_restart_and_three_dated_sessions(tmp_path):
    db=tmp_path/'cli.db'; log=tmp_path/'cli.jsonl'
    def run(session, day, lines):
        proc=subprocess.run([sys.executable,'-m','servicemate.cli','--provider','stub','--db',str(db),'--log',str(log),'--session',session,'--date',day],input='\n'.join(lines+['exit'])+'\n',text=True,capture_output=True,timeout=15)
        assert proc.returncode==0,proc.stderr+proc.stdout
        return proc.stdout
    a=run('A','2026-09-10',['I prefer morning slots','yes','Book the clubhouse on 2026-09-20'])
    assert 'Shall I' in a
    a2=run('A','2026-09-10',['yes']); assert 'Booked.' in a2
    b=run('B','2026-10-12',['what do you remember about me?','I prefer evening slots','yes']); assert 'morning' in b
    c=run('C','2026-11-05',['what do you remember about me?','forget my preferred slot']); assert 'evening' in c
    d=run('D','2026-11-06',['what do you remember about me?']); assert 'morning' not in d and 'evening' not in d
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT COUNT(*) FROM booking').fetchone()[0]==1
        assert conn.execute('SELECT COUNT(*) FROM memory_fact').fetchone()[0]==0
