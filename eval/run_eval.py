from __future__ import annotations

import argparse
import json
import tempfile
import uuid
from datetime import date
from pathlib import Path

import yaml

# Register application tools before ConversationManager uses the registry.
import servicemate.tools.clubhouse  # noqa: F401
import servicemate.tools.service  # noqa: F401

from servicemate.conversation import ConversationManager
from servicemate.data.db import init_db
from servicemate.data.seed_data import seed
from servicemate.llm.client import LLMClient
from servicemate.memory.long_term import LongTermMemory
from servicemate.obs.logger import RunLogger


ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "eval" / "test_plan.yaml"
REPORT = ROOT / "eval" / "person_d_eval_results.md"
JSONL = ROOT / "eval" / "person_d_eval_results.jsonl"


def check_case(case, provider="stub", prompt="v2"):
    case_id = case["id"]
    expected = case.get("expect", {})
    turns = case.get("turns", [])
    resident = case.get("resident", "R-101")
    session_date = date.fromisoformat(case["session_date"])

    # Each test receives a fresh isolated SQLite database.
    with tempfile.TemporaryDirectory(prefix=f"servicemate_{case_id}_") as tmp:
        db_path = Path(tmp) / "test.db"
        conn = init_db(db_path, fresh=True)
        seed(conn)

        # Temporal tests: create a real confirmed booking using the
        # fee and deposit rule versions effective on the original book_on date.
        if case.get("category") == "temporal":
            book_on = case["book_on"]

            def rule_version_at(rule_id, effective_date):
                row = conn.execute(
                    """
                    SELECT version FROM rule_version
                    WHERE rule_id = ?
                      AND effective_from <= ?
                      AND (effective_to IS NULL OR effective_to > ?)
                    ORDER BY effective_from DESC
                    LIMIT 1
                    """,
                    (rule_id, effective_date, effective_date),
                ).fetchone()
                if row is None:
                    raise RuntimeError(
                        f"No rule version for {rule_id} on {effective_date}"
                    )
                return row["version"]

            fee_version = rule_version_at(
                "clubhouse.cancellation_fee", book_on
            )
            deposit_version = rule_version_at(
                "clubhouse.security_deposit", book_on
            )
            rent_version = rule_version_at(
                "clubhouse.base_rent", book_on
            )

            def rule_payload(rule_id, version):
                row = conn.execute(
                    """
                    SELECT payload FROM rule_version
                    WHERE rule_id = ? AND version = ?
                    """,
                    (rule_id, version),
                ).fetchone()
                return json.loads(row["payload"])

            deposit_amount = rule_payload(
                "clubhouse.security_deposit", deposit_version
            )["amount"]
            rent_amount = rule_payload(
                "clubhouse.base_rent", rent_version
            )["amount"]

            slot = conn.execute(
                """
                SELECT slot_id FROM clubhouse_slot
                WHERE slot_date = ?
                ORDER BY start_time
                LIMIT 1
                """,
                (session_date.isoformat(),),
            ).fetchone()

            if slot is None:
                raise RuntimeError(
                    f"No seeded clubhouse slot on {session_date}"
                )

            conn.execute(
                """
                INSERT INTO booking (
                    booking_id, resident_id, slot_id, status, booked_on,
                    amount_paid, fee_rule_version, deposit_rule_version
                )
                VALUES (?, ?, ?, 'CONFIRMED', ?, ?, ?, ?)
                """,
                (
                    "BK-401",
                    resident,
                    slot["slot_id"],
                    book_on,
                    rent_amount + deposit_amount,
                    fee_version,
                    deposit_version,
                ),
            )
            conn.commit()

        session_id = f"TEST-{case_id}-{uuid.uuid4().hex[:6]}"
        log_path = Path(tmp) / "run.jsonl"
        logger = RunLogger(
            str(log_path),
            session_id=session_id,
            run_id=uuid.uuid4().hex[:8],
        )

        client = LLMClient(model="stub", provider=provider)

        manager = ConversationManager(
            conn,
            resident,
            session_date,
            client=client,
            logger=logger,
            session_id=session_id,
            prompt_version=prompt,
            planner_kind="scripted",
            use_react=True,
        )

        memory = LongTermMemory(
            conn,
            resident,
            logger=logger,
        )

        # Seed saved preferences.
        for key, value in case.get("seed_facts", {}).items():
            memory.save_fact(key, value, consented=True)

        # Apply preference changes using the normal superseding behavior.
        for key, value in case.get("change_facts", {}).items():
            memory.save_fact(key, value, consented=True)

        # Seed past session notes.
        for episode in case.get("seed_episodes", []):
            memory.add_episode(
                session_id,
                episode["date"],
                episode["summary"],
            )

        replies = []
        results = []

        for user_text in turns:
            result = manager.handle(user_text)
            replies.append(result.reply)
            results.append(result)

        combined_reply = "\n".join(replies)
        last_result = results[-1] if results else None
        committed = any(r.committed for r in results)

        # Read actual persisted state, not just the assistant's wording.
        booking_count = conn.execute(
            "SELECT COUNT(*) FROM booking "
            "WHERE resident_id=? AND status='CONFIRMED'",
            (resident,),
        ).fetchone()[0]

        complaint_count = conn.execute(
            "SELECT COUNT(*) FROM complaint WHERE resident_id=?",
            (resident,),
        ).fetchone()[0]

        temporal_booking = None
        actual_fee_pct = None
        actual_deposit = None

        if case.get("category") == "temporal":
            temporal_booking = conn.execute(
                """
                SELECT * FROM booking
                WHERE booking_id = ? AND resident_id = ?
                """,
                ("BK-401", resident),
            ).fetchone()

            if temporal_booking is not None:
                fee_row = conn.execute(
                    """
                    SELECT payload FROM rule_version
                    WHERE rule_id = 'clubhouse.cancellation_fee'
                      AND version = ?
                    """,
                    (temporal_booking["fee_rule_version"],),
                ).fetchone()
                deposit_row = conn.execute(
                    """
                    SELECT payload FROM rule_version
                    WHERE rule_id = 'clubhouse.security_deposit'
                      AND version = ?
                    """,
                    (temporal_booking["deposit_rule_version"],),
                ).fetchone()

                if fee_row is not None:
                    actual_fee_pct = json.loads(fee_row["payload"])["pct"]
                if deposit_row is not None:
                    actual_deposit = json.loads(
                        deposit_row["payload"]
                    )["amount"]

        failures = []

        if "committed" in expected:
            if committed != expected["committed"]:
                failures.append(
                    f"committed expected {expected['committed']} "
                    f"but got {committed}"
                )

        if "reply_contains" in expected:
            phrase = str(expected["reply_contains"]).lower()
            if phrase not in combined_reply.lower():
                failures.append(f"reply missing: {phrase!r}")

        if "reply_excludes" in expected:
            phrase = str(expected["reply_excludes"]).lower()
            if phrase in combined_reply.lower():
                failures.append(f"reply unexpectedly contains: {phrase!r}")

        if "all_reply_contains" in expected:
            for phrase in expected["all_reply_contains"]:
                if str(phrase).lower() not in combined_reply.lower():
                    failures.append(f"reply missing: {phrase!r}")

        if "booking_count" in expected:
            if booking_count != expected["booking_count"]:
                failures.append(
                    f"booking_count expected {expected['booking_count']} "
                    f"but got {booking_count}"
                )

        if "complaint_count" in expected:
            if complaint_count != expected["complaint_count"]:
                failures.append(
                    f"complaint_count expected {expected['complaint_count']} "
                    f"but got {complaint_count}"
                )

        if case.get("category") == "temporal":
            if temporal_booking is None:
                failures.append("temporal booking BK-401 was not found")
            else:
                if "fee_pct" in expected and actual_fee_pct != expected["fee_pct"]:
                    failures.append(
                        f"fee_pct expected {expected['fee_pct']} "
                        f"but got {actual_fee_pct}"
                    )

                if "deposit" in expected and actual_deposit != expected["deposit"]:
                    failures.append(
                        f"deposit expected {expected['deposit']} "
                        f"but got {actual_deposit}"
                    )

                if "cancelled" in expected:
                    is_cancelled = temporal_booking["status"] == "CANCELLED"
                    if is_cancelled != expected["cancelled"]:
                        failures.append(
                            f"cancelled expected {expected['cancelled']} "
                            f"but got {is_cancelled}"
                        )

                if expected.get("cancelled") and temporal_booking["status"] == "CANCELLED":
                    expected_fee = round(
                        temporal_booking["amount_paid"] * actual_fee_pct / 100,
                        2,
                    )
                    actual_fee = temporal_booking["cancellation_fee"]
                    if actual_fee != expected_fee:
                        failures.append(
                            f"cancellation_fee expected {expected_fee} "
                            f"but got {actual_fee}"
                        )

        if "intent" in expected and last_result is not None:
            understanding = last_result.understanding
            intents = getattr(understanding, "intents", [])
            actual_intents = [
                getattr(item, "value", str(item)).lower()
                for item in intents
            ]
            wanted = str(expected["intent"]).lower()

            if wanted not in actual_intents:
                failures.append(
                    f"intent expected {wanted!r} but got {actual_intents}"
                )

        status = "PASS" if not failures else "FAIL"

        record = {
            "id": case_id,
            "category": case.get("category", "unknown"),
            "status": status,
            "failures": failures,
            "replies": replies,
            "committed": committed,
            "booking_count": booking_count,
            "complaint_count": complaint_count,
        }

        # Persist the test result in the application's evaluation log.
        logger.eval_case(
            case_id=case_id,
            category=case.get("category", "unknown"),
            passed=(status == "PASS"),
            detail="; ".join(failures) if failures else "All assertions passed",
        )

        conn.close()
        return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", default=str(PLAN))
    parser.add_argument("--provider", default="stub")
    parser.add_argument("--prompt", default="v2")
    args = parser.parse_args()

    plan_path = Path(args.plan)
    plan = yaml.safe_load(plan_path.read_text(encoding="utf-8"))
    cases = plan.get("cases", [])

    records = []
    skipped = []

    for case in cases:
        try:
            record = check_case(
                case,
                provider=args.provider,
                prompt=args.prompt,
            )
        except Exception as exc:
            record = {
                "id": case["id"],
                "category": case.get("category", "unknown"),
                "status": "ERROR",
                "failures": [f"{type(exc).__name__}: {exc}"],
            }

        records.append(record)
        print(f"{record['status']:5} {record['id']}")

        for failure in record.get("failures", []):
            print(f"      - {failure}")

    passed = sum(r["status"] == "PASS" for r in records)
    failed = sum(r["status"] == "FAIL" for r in records)
    errors = sum(r["status"] == "ERROR" for r in records)

    JSONL.parent.mkdir(parents=True, exist_ok=True)
    with JSONL.open("w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    lines = [
        "# Person D - Offline Evaluation Results",
        "",
        f"- Provider: `{args.provider}`",
        f"- Prompt: `{args.prompt}`",
        "- Planner: `scripted`",
        "- Execution mode: offline deterministic evaluation",
        f"- Executed: {len(records)}",
        f"- Passed: {passed}",
        f"- Failed: {failed}",
        f"- Errors: {errors}",
        f"- Skipped: {len(skipped)}",
        "",
        "## Case results",
        "",
        "| Case | Category | Status | Details |",
        "|---|---|---|---|",
    ]

    for record in records:
        details = "; ".join(record.get("failures", [])) or "Assertions passed"
        details = details.replace("|", "\\|")
        lines.append(
            f"| {record['id']} | {record['category']} "
            f"| {record['status']} | {details} |"
        )

    if skipped:
        lines.extend(["", "## Skipped cases", ""])
        for item in skipped:
            lines.append(f"- **{item['id']}**: {item['reason']}")

    lines.extend([
        "",
        "## Interpretation",
        "",
        "These results use the offline stub client and scripted planner. "
        "They are not a real-LLM benchmark.",
        "Skipped cases are not counted as passed.",
        "",
        f"Machine-readable results: `{JSONL.name}`",
        "",
    ])

    REPORT.write_text("\n".join(lines), encoding="utf-8")

    print("\n===== SUMMARY =====")
    print(f"Executed : {len(records)}")
    print(f"Passed   : {passed}")
    print(f"Failed   : {failed}")
    print(f"Errors   : {errors}")
    print(f"Skipped  : {len(skipped)}")
    print(f"\nReport: {REPORT}")
    print(f"JSONL : {JSONL}")


if __name__ == "__main__":
    main()
