"""Storage. SQLite locally, PostgreSQL in production (set DATABASE_URL)."""
import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import (Column, Float, Integer, MetaData, String, Table, Text, UniqueConstraint,
                        create_engine, insert, select, update)

from .config import settings

meta = MetaData()

conversations = Table(
    "conversations", meta,
    Column("id", String(40), primary_key=True),
    Column("tenant", String(20), index=True),
    Column("awb", String(80), index=True),
    Column("source", String(12)),
    Column("brand", String(120)), Column("customer_name", String(200)), Column("phone", String(40)),
    Column("reason", String(40)), Column("language", String(12)),
    Column("mode", String(10), default="agent"),
    Column("status", String(20), index=True), Column("outcome", String(30)),
    Column("state", Text), Column("ndr", Text),
    Column("reminded", Integer, default=0), Column("tokens", Integer, default=0),
    Column("created_at", Float), Column("updated_at", Float), Column("resolved_at", Float),
)
messages = Table(
    "messages", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("conversation_id", String(40), index=True),
    Column("sender", String(10)), Column("text", Text), Column("created_at", Float),
)
events = Table(
    "events", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("conversation_id", String(40), index=True), Column("awb", String(80), index=True),
    Column("kind", String(40)), Column("detail", Text), Column("created_at", Float),
)
# One row per intended TMS write. It is stored before the first attempt, so a crash or a
# lost response can always be replayed with the same idempotency key.
operations = Table(
    "operations", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("conversation_id", String(40), index=True), Column("awb", String(80)),
    Column("action", String(20)), Column("payload", Text), Column("idem_key", String(80)),
    Column("status", String(12), index=True), Column("attempts", Integer, default=0),
    Column("error", Text), Column("created_at", Float), Column("updated_at", Float),
    UniqueConstraint("idem_key"),
)
optouts = Table(
    "optouts", meta,
    Column("tenant", String(20), primary_key=True), Column("contact", String(80), primary_key=True),
    Column("created_at", Float),
)
tenants = Table(
    "tenants", meta,
    Column("id", String(20), primary_key=True), Column("api_key", Text),
)

engine = None


def init(url=None):
    global engine
    url = url or settings.database_url
    args = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {"pool_pre_ping": True}
    engine = create_engine(url, **args)
    meta.create_all(engine)


def ts():
    return datetime.now(timezone.utc).timestamp()


def new_id():
    return uuid.uuid4().hex


def run(stmt):
    with engine.begin() as c:
        return c.execute(stmt)


def rows(stmt):
    with engine.connect() as c:
        return [dict(r) for r in c.execute(stmt).mappings()]


def one(stmt):
    found = rows(stmt)
    return found[0] if found else None


def get_conversation(cid):
    row = one(select(conversations).where(conversations.c.id == cid))
    if row:
        row["state"], row["ndr"] = json.loads(row["state"]), json.loads(row["ndr"])
    return row


def save_conversation(conv, **changes):
    conv.update(changes)
    values = {**changes, "state": json.dumps(conv["state"], ensure_ascii=False), "updated_at": ts()}
    run(update(conversations).where(conversations.c.id == conv["id"]).values(**values))


def add_message(cid, sender, text):
    run(insert(messages).values(conversation_id=cid, sender=sender, text=text, created_at=ts()))


def add_event(conv, kind, detail=""):
    from .pii import mask
    known = [conv.get("customer_name")]
    run(insert(events).values(conversation_id=conv["id"], awb=conv["awb"], kind=kind,
                              detail=mask(detail, known), created_at=ts()))
