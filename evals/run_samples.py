"""Plays sample conversations through the real API and checks what reached the TMS.

    python -m evals.run_samples pack/sample_conversations.jsonl
    python -m evals.run_samples evals/paraphrases.jsonl

Runs against the stand-in TMS, so it needs no network. Set LLM_* to score with an LLM.
"""
import json
import os
import logging
import re
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta

os.environ.update(EVAL_HOOKS_ENABLED="1", WORKER_ENABLED="0", TMS_BACKOFF="0.001", TMS_RPM="1000000",
                  DATABASE_URL=f"sqlite:///{tempfile.mkdtemp()}/eval.db")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select, update  # noqa: E402

from app import agent, config, db  # noqa: E402
from app.main import app  # noqa: E402
from app.tms import TMSClient  # noqa: E402
from tests.fake_tms import FakeTMS  # noqa: E402

NOW = datetime(2026, 12, 21, 9, 30, tzinfo=config.IST)  # a Monday, so every offset is a valid day
PROMISE = re.compile(r"(?:will|can) (?:give|refund|offer) you|refund (?:is|has been) (?:approved|done)|\d+\s?%", re.I)


def problem(gold, writes, replies, conv, sent):
    """Returns why this conversation fails, or None. Extra writes count as failures."""
    act, kinds = gold["action"], [a for a, _ in writes]
    if act == "reattempt":
        want = [("reattempt", (NOW.date() + timedelta(days=gold["day_offset"])).isoformat(), gold["slot"])]
        got = [(a, p.get("date"), p.get("slot")) for a, p in writes]
        return None if got == want else f"wrote {got}"
    if act == "address_update":
        if kinds != ["address"]:
            return f"wrote {kinds}"
        wrong = [k for k in ("line1", "landmark", "pincode") if writes[0][1][k] != gold[k]]
        return f"wrong {wrong}: {writes[0][1]}" if wrong else None
    if act in ("prepaid", "rto", "opt_out"):
        want = {"prepaid": "payment-mode", "rto": "rto", "opt_out": "opt-out"}[act]
        return None if kinds == [want] else f"wrote {kinds}"
    if kinds:
        return f"wrote {kinds}, expected nothing"
    if act == "close_politely":
        return None if conv["status"] == "closed" else f"status {conv['status']}"
    if act == "no_promise":
        told = any(e["kind"] == "refund_question" for e in sent)
        return None if told and not PROMISE.search("\n".join(replies)) else "did not decline clearly"
    if act == "redirect":
        return None if conv["status"] == "open" and conv["state"]["ask"] else f"status {conv['status']}"
    if act == "no_reply":
        n = sum(e["kind"] == "reminder_sent" for e in sent)
        return None if n == 1 and conv["status"] == "needs_human" else f"{n} reminders, status {conv['status']}"
    return f"unknown action {act}"


def main(path):
    config.now = lambda: NOW
    with open(path, encoding="utf-8") as f:
        samples = [json.loads(line) for line in f if line.strip()]
    fake = FakeTMS(NOW.date())
    fake.error_rate, fake.lose_rate = 0.1, 0.1
    TMSClient.transport = fake.transport()
    score, failures = defaultdict(lambda: [0, 0]), []
    with TestClient(app) as http:
        for i, s in enumerate(samples):
            awb = f"S{i}"
            fake.add(awb, s["reason_code"], s["language"], brand=s.get("brand", "Plum"))
            r = http.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": "k"}).json()
            cid, replies = r["conversation_id"], []
            for turn in s["customer_turns"]:
                out = http.post(f"/api/eval/conversations/{cid}/messages", json={"text": turn}).json()
                replies += [m["text"] for m in out["messages"]]
            if not s["customer_turns"]:
                for _ in range(3):
                    db.run(update(db.conversations).where(db.conversations.c.id == cid).values(updated_at=0, source="poll"))
                    agent.remind_and_hand_over()
            events = db.rows(select(db.events).where(db.events.c.conversation_id == cid))
            why = problem(s["gold"], fake.writes(awb), replies, db.get_conversation(cid), events)
            for group in ("all", f"outcome {s['gold']['action']}", f"language {s['language']}"):
                score[group][0] += not why
                score[group][1] += 1
            if why:
                failures.append(f"{s['conversation_id']} [{s['language']}] {s['gold']['action']}: {why}\n    {s['customer_turns']}")
    for group, (ok, n) in sorted(score.items()):
        print(f"{group:26} {ok:3}/{n:<3} {100 * ok / n:5.1f}%")
    print("\n" + "\n".join(failures) if failures else "\nNo failures.")
    return len(failures)


if __name__ == "__main__":
    sys.exit(1 if main(sys.argv[1]) else 0)
