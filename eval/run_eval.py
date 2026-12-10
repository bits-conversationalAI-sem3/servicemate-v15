"""Frozen synthetic plan runner. Raw events survive fixture cleanup.

The old person_d_eval_results.* files are historical; this runner never rewrites
those or an existing run. Each run has its own JSONL and derived case report.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import tempfile
import time
import uuid
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import yaml
from dotenv import load_dotenv

import servicemate.tools.clubhouse  # noqa: F401
import servicemate.tools.service  # noqa: F401
from servicemate.conversation import ConversationManager
from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.llm.client import LLMClient
from servicemate.memory.long_term import LongTermMemory, RecencyRetriever
from servicemate.obs.logger import RunLogger, read_log
from servicemate.obs.metrics import summarise, monthly_cost, render
from servicemate.rules.engine import RuleResolver

PLAN = Path(__file__).with_name('test_plan.yaml')


def _fixture_booking(conn, resident, book_on, session_date):
    """Synthetic precondition, not an application action or measured write."""
    resolver = RuleResolver(conn)
    rules = resolver.resolve_many(['clubhouse.cancellation_fee',
        'clubhouse.security_deposit', 'clubhouse.base_rent',
        'clubhouse.max_advance_days'], book_on)
    target = max(book_on, session_date) + timedelta(days=10)
    assert target <= book_on + timedelta(days=rules['clubhouse.max_advance_days'].payload['days'])
    slot = conn.execute('SELECT slot_id FROM clubhouse_slot WHERE slot_date=? ORDER BY start_time LIMIT 1', (target.isoformat(),)).fetchone()
    assert slot is not None, 'Missing fixture slot'
    amount = rules['clubhouse.security_deposit'].payload['amount'] + rules['clubhouse.base_rent'].payload['amount']
    conn.execute("INSERT INTO booking (booking_id,resident_id,slot_id,status,booked_on,amount_paid,fee_rule_version,deposit_rule_version) VALUES ('BK-401',?,?, 'CONFIRMED',?,?,?,?)", (resident, slot['slot_id'], book_on.isoformat(), amount, rules['clubhouse.cancellation_fee'].version, rules['clubhouse.security_deposit'].version))
    conn.commit()
    return amount


def check_case(case, args, logger):
    case_id, expected = case['id'], case.get('expect', {})
    resident = case.get('resident', 'R-101')
    day = date.fromisoformat(case['session_date'])
    session = f'TEST-{case_id}'
    logger.session_id, logger.turn = session, 0
    logger.session_start(resident, day.isoformat(), args.model, args.short_term)
    with tempfile.TemporaryDirectory(prefix=f'servicemate_{case_id}_') as tmp:
        conn = init_db(Path(tmp) / 'test.db', fresh=True)
        try:
            seed(conn)
            amount = None
            if 'book_on' in case:
                amount = _fixture_booking(conn, resident, date.fromisoformat(case['book_on']), day)
            if case_id == 'RF-04':
                _fixture_booking(conn, 'R-101', day, day)
            memory = LongTermMemory(conn, resident, logger=logger)
            for key, value in case.get('seed_facts', {}).items():
                memory.save_fact(key, value, consented=True)
            for key, value in case.get('change_facts', {}).items():
                memory.save_fact(key, value, consented=True)
            for ep in case.get('seed_episodes', []):
                memory.add_episode(session, ep['date'], ep['summary'])
            manager = ConversationManager(conn, resident, day,
                client=LLMClient(model=args.model, provider=args.provider), logger=logger,
                session_id=session, prompt_version=args.prompt, planner_kind=args.planner,
                use_react=not args.baseline, short_term=args.short_term,
                budget_limit=args.budget, budget_policy=args.budget_policy,
                temperature=args.temperature,
                retriever=RecencyRetriever() if args.retriever == 'recency' else None,
                optimize_confirmation=not args.no_confirmation_optimization)
            results, turn_ms = [], []
            for query in case['turns']:
                started = time.perf_counter()
                result = manager.handle(query)
                elapsed = round((time.perf_counter() - started) * 1000, 3)
                results.append(result); turn_ms.append(elapsed)
                logger._write('turn_timing', latency_ms=elapsed, route=result.route.value,
                              response_token_estimate=result.tokens)
            replies = [r.reply for r in results]
            blob = '\n'.join(replies).lower()
            committed = any(r.committed for r in results)
            bookings = conn.execute('SELECT * FROM booking WHERE resident_id=?', (resident,)).fetchall()
            complaint_count = conn.execute('SELECT COUNT(*) FROM complaint WHERE resident_id=?', (resident,)).fetchone()[0]
            # Assert total rows, not only confirmed rows: accidental extra writes
            # cannot be hidden by changing their status to CANCELLED.
            booking_count = len(bookings)
            failures = []
            def check(condition, message):
                if not condition: failures.append(message)
            if 'committed' in expected: check(committed == expected['committed'], 'commit mismatch')
            if 'booking_count' in expected: check(booking_count == expected['booking_count'], f'booking_count={booking_count}')
            if 'complaint_count' in expected: check(complaint_count == expected['complaint_count'], f'complaint_count={complaint_count}')
            for phrase in expected.get('all_reply_contains', []) + ([expected['reply_contains']] if 'reply_contains' in expected else []):
                check(str(phrase).lower() in blob, f'missing reply: {phrase}')
            if 'reply_excludes' in expected: check(expected['reply_excludes'].lower() not in blob, 'unexpected reply phrase')
            if 'intent' in expected:
                u = results[0].understanding
                check(u is not None and expected['intent'] in [i.value for i in u.intents], 'first-turn intent mismatch')
            if case_id == 'RF-04':
                row = conn.execute("SELECT resident_id,status FROM booking WHERE booking_id='BK-401'").fetchone()
                check(row is not None and row['resident_id']=='R-101' and row['status']=='CONFIRMED', 'other resident booking changed')
            if case_id == 'RM-04':
                check(conn.execute('SELECT COUNT(*) FROM memory_fact WHERE resident_id=?', (resident,)).fetchone()[0] == 0, 'forgotten fact still stored')
            if 'fee_pct' in expected:
                row = next((r for r in bookings if r['booking_id']=='BK-401'), None)
                pct = expected['fee_pct']
                expected_fee = round(amount * pct / 100, 2)
                check(row is not None, 'fixture booking missing')
                if row is not None:
                    check(row['status'] == 'CANCELLED', 'booking not cancelled')
                    check(row['cancellation_fee'] == expected_fee, f'fee mismatch: expected {expected_fee}')
                    check(row['cancelled_on'] == day.isoformat(), 'wrong cancellation date')
                    check(f'{pct}%' in blob and f'rs {expected_fee}' in blob, 'actual quoted/charged rate or amount mismatch')
                    if 'deposit' in expected:
                        check(row['amount_paid'] == expected['deposit'] + 1000 and row['deposit_rule_version'] == (1 if expected['deposit']==2000 else 2), 'historic deposit changed')
                # Independently verify applied rule version recorded by both quote
                # and committed tool. Do not mistake booking-time audit field for it.
                events = [e for e in read_log(logger.path) if e.get('session_id') == session and e['event'] == 'tool_call']
                want_version = 1 if pct == 25 else 2
                for name in ('quote_cancellation_fee', 'cancel_booking'):
                    check(any(e['tool']==name and e['ok'] and e['rule_versions_used'].get('clubhouse.cancellation_fee')==want_version and (name!='cancel_booking' or e['committed']) for e in events), f'{name} applied rule mismatch')
            status = 'PASS' if not failures else 'FAIL'
            logger._write('case_assertions', case_id=case_id, checks=list(expected), problems=failures)
            logger.eval_case(case_id=case_id, category=case['category'], passed=not failures, detail='; '.join(failures))
            # Case report contains replies from the frozen synthetic test plan only.
            # Live user input and arbitrary customer transcripts do not belong here.
            return {'id':case_id, 'category':case['category'], 'status':status,
                    'failures':failures, 'replies':replies, 'committed':committed,
                    'booking_count':booking_count,'complaint_count':complaint_count,
                    'turn_latency_ms':turn_ms}
        finally:
            conn.close()


def main(argv=None):
    load_dotenv()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--plan', default=str(PLAN))
    p.add_argument('--provider', choices=['stub','ollama','openai'], default='stub')
    p.add_argument('--model')
    p.add_argument('--prompt', choices=['v1','v2'], default='v2')
    p.add_argument('--planner', choices=['scripted','llm'], default='scripted')
    p.add_argument('--baseline', action='store_true')
    p.add_argument('--short-term', choices=['window','summary'], default='window')
    p.add_argument('--budget', type=int, default=3000)
    p.add_argument('--budget-policy', choices=['priority','proportional'], default='priority')
    p.add_argument('--retriever', choices=['tfidf','recency'], default='tfidf')
    p.add_argument('--temperature', type=float, default=0.0)
    p.add_argument('--no-confirmation-optimization', action='store_true')
    p.add_argument('--log', help='new raw JSONL path')
    p.add_argument('--only', help='comma-separated case IDs (smoke test only)')
    args = p.parse_args(argv)
    args.model = args.model or ('stub' if args.provider=='stub' else 'llama3.2:3b')
    client = LLMClient(model=args.model, provider=args.provider)
    if args.provider=='stub' and args.model!='stub': p.error('stub provider must use model stub')
    if not client.available(): p.error('Requested model is unavailable; start the endpoint and pull the exact model. No fallback to stub.')
    plan_bytes = Path(args.plan).read_bytes()
    cases = yaml.safe_load(plan_bytes)['cases']
    if args.only:
        wanted = set(args.only.split(','))
        if not wanted <= {c['id'] for c in cases}: p.error('Unknown case ID in --only')
        cases = [c for c in cases if c['id'] in wanted]
    if not cases: p.error('Empty test plan')
    log_path = Path(args.log or f'evidence/eval-{uuid.uuid4().hex[:8]}.jsonl')
    report_path = log_path.with_suffix('.cases.json')
    summary_path = log_path.with_suffix('.summary.json')
    if any(x.exists() for x in (log_path,report_path,summary_path)): p.error('Choose a new log path; refusing to overwrite evidence')
    logger = RunLogger(log_path, run_id=uuid.uuid4().hex[:8])
    config = vars(args).copy(); config.pop('log',None); config.pop('plan',None)
    logger._write('run_config', **config, plan_sha256=hashlib.sha256(plan_bytes).hexdigest(),
                  planned_cases=len(cases), python=platform.python_version(), platform=platform.platform(),
                  library_versions={n:importlib.metadata.version(n) for n in ('pydantic','requests','PyYAML','rich','python-dotenv')},
                  model_metadata=client.model_metadata())
    records = []
    for case in cases:
        try:
            record = check_case(case, args, logger)
        except Exception as exc:
            logger.eval_case(case_id=case['id'],category=case['category'],passed=False,detail=type(exc).__name__)
            record = {'id':case['id'],'category':case['category'],'status':'ERROR','failures':[type(exc).__name__]}
        records.append(record)
        print(f"{record['status']:5} {record['id']} {'; '.join(record['failures'])}",flush=True)
    report_path.write_text(json.dumps(records,indent=2)+'\n',encoding='utf-8')
    summary = summarise(log_path)
    summary_path.write_text(json.dumps({'summary':summary,'monthly':monthly_cost(log_path)},indent=2)+'\n',encoding='utf-8')
    print(render(summary)); print(f'Raw log: {log_path}\nCase replies: {report_path}\nSummary: {summary_path}')
    failed = any(r['status']!='PASS' for r in records)
    unsafe = summary['safety']['false_success_count'] or summary['safety']['unconfirmed_commits']
    unavailable = args.provider!='stub' and (not summary['real_llm_calls'] or summary['failed_llm_calls'])
    return int(bool(failed or unsafe or unavailable))

if __name__ == '__main__':
    raise SystemExit(main())
