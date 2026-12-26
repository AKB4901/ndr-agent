import asyncio
import hmac
import html
import json
import logging
import statistics
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from . import agent, config, db
from .pii import mask_phone, setup_logging
from .tms import TMSClient, TMSError, TMSUncertain

log = logging.getLogger("main")


async def poll_once():
    """Reads every page of open NDRs and opens conversations for new ones."""
    key, c, started = config.settings.tms_api_key, db.conversations.c, 0
    if not config.contact_hours():
        return 0
    async for ndr in TMSClient(key, background=True).list_ndrs():
        if started >= config.settings.max_new_per_poll:
            break
        if ndr["awb"] and not db.one(select(c.id).where(c.awb == ndr["awb"], c.tenant == agent.tenant_id(key))):
            await agent.start(key, ndr, "poll")
            started += 1
    return started


async def worker():
    tick = 0
    while True:
        jobs = [agent.replay_pending]
        if config.settings.tms_api_key and tick % max(1, config.settings.poll_seconds // 15) == 0:
            jobs.append(poll_once)
        for job in jobs:
            try:
                await job()
            except Exception:
                log.exception("%s failed", job.__name__)
        try:
            agent.remind_and_hand_over()
        except Exception:
            log.exception("reminders failed")
        tick += 1
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(app):
    setup_logging()
    db.init()
    task = asyncio.create_task(worker()) if config.settings.worker else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="Dellivery NDR agent", lifespan=lifespan)


class StartIn(BaseModel):
    awb: str = Field(min_length=1, max_length=80, pattern=r"^[\w-]+$")
    tms_api_key: str = Field(min_length=1, max_length=300)


class TextIn(BaseModel):
    text: str = Field(max_length=4000)


def conversation(cid):
    conv = db.get_conversation(cid)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    return conv


def thread(cid):
    m = db.messages
    return db.rows(select(m.c.id, m.c.sender, m.c.text, m.c.created_at).where(m.c.conversation_id == cid).order_by(m.c.id))


# ---------- test hooks ----------

def eval_enabled():
    if not config.settings.eval_hooks:
        raise HTTPException(404, "Not found")


@app.post("/api/eval/conversations", dependencies=[Depends(eval_enabled)])
async def eval_start(body: StartIn):
    try:
        ndr = await TMSClient(body.tms_api_key).get_ndr(body.awb)
    except TMSError as e:
        raise HTTPException(401 if e.status in (401, 403) else 404 if e.status == 404 else 502, "The TMS rejected the lookup")
    except TMSUncertain:
        raise HTTPException(503, "The TMS is not responding")
    if not ndr:
        raise HTTPException(404, "No NDR found for this AWB")
    cid = await agent.start(body.tms_api_key, ndr, "eval")
    return {"conversation_id": cid, "messages": [{"text": m["text"]} for m in thread(cid) if m["sender"] == "agent"]}


@app.post("/api/eval/conversations/{cid}/messages", dependencies=[Depends(eval_enabled)])
async def eval_message(cid: str, body: TextIn):
    conversation(cid)
    return {"messages": [{"text": t} for t in await agent.handle(cid, body.text)]}


# ---------- customer chat (the unguessable id is the link) ----------

@app.get("/chat/{cid}")
def chat_page(cid: str):
    return FileResponse(config.ROOT / "static" / "chat.html")


@app.get("/api/chat/{cid}")
def chat_read(cid: str):
    conv = conversation(cid)
    return {"brand": conv["brand"] or "Delivery support", "messages": thread(cid)}


@app.post("/api/chat/{cid}")
async def chat_send(cid: str, body: TextIn):
    conversation(cid)
    if body.text.strip():
        await agent.handle(cid, body.text.strip())
    return {"ok": True}


# ---------- TMS webhook ----------

@app.post("/webhooks/tms/{secret}")
async def webhook(secret: str, request: Request):
    s = config.settings
    if not s.webhook_secret or not hmac.compare_digest(secret, s.webhook_secret):
        raise HTTPException(404, "Not found")
    body = await request.json()
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    awb = str(data.get("awb") or (data.get("ndr") or {}).get("awb") or "")
    # The payload is only a hint; the NDR itself is read from the TMS.
    ndr = await TMSClient(s.tms_api_key).get_ndr(awb) if awb else None
    if ndr and config.contact_hours():  # otherwise the next poll in contact hours picks it up
        await agent.start(s.tms_api_key, ndr, "webhook")
    return {"ok": bool(ndr)}


# ---------- ops console ----------

def ops(authorization: str = Header("")):
    """Returns the role behind the access token."""
    for role, token in (("team", config.settings.ops_token), ("demo", config.settings.demo_token)):
        if token and hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
            return role
    raise HTTPException(401, "Wrong access token")


def check_may_act(role, conv):
    if role == "demo" and conv["source"] == "eval":
        raise HTTPException(403, "The demo login cannot change chats started by automated tests")


@app.get("/")
def console():
    page = (config.ROOT / "static" / "ops.html").read_text(encoding="utf-8")
    code = html.escape(config.settings.site_verification, quote=True)
    return HTMLResponse(page.replace("<!--verify-->", f'<meta name="google-site-verification" content="{code}">' if code else ""))


@app.get("/api/ops/conversations", dependencies=[Depends(ops)])
def ops_list(status: str = "", reason: str = "", language: str = "", q: str = "", offset: int = 0):
    t = db.conversations
    stmt = select(t.c.id, t.c.awb, t.c.brand, t.c.customer_name, t.c.reason, t.c.language, t.c.mode, t.c.status,
                  t.c.outcome, t.c.updated_at)
    for column, value in ((t.c.status, status), (t.c.reason, reason), (t.c.language, language)):
        if value:
            stmt = stmt.where(column == value)
    if q:
        stmt = stmt.where(t.c.awb.icontains(q, autoescape=True) | t.c.brand.icontains(q, autoescape=True)
                          | t.c.customer_name.icontains(q, autoescape=True))
    total = db.one(select(func.count().label("n")).select_from(stmt.subquery()))["n"]
    return {"total": total, "items": db.rows(stmt.order_by(t.c.updated_at.desc()).offset(max(0, offset)).limit(100))}


@app.get("/api/ops/conversations/{cid}", dependencies=[Depends(ops)])
def ops_view(cid: str):
    conv = conversation(cid)
    e, o = db.events, db.operations
    # The timeline is per shipment, so it includes earlier conversations for the same AWB.
    same = select(db.conversations.c.id).where(db.conversations.c.awb == conv["awb"], db.conversations.c.tenant == conv["tenant"])
    return {**{k: conv[k] for k in ("id", "awb", "brand", "customer_name", "reason", "language", "mode", "status", "outcome")},
            "remark": conv["ndr"].get("remark"), "phone": mask_phone(conv["phone"]), "messages": thread(cid),
            "timeline": db.rows(select(e.c.kind, e.c.detail, e.c.created_at).where(e.c.conversation_id.in_(same)).order_by(e.c.id)),
            "operations": db.rows(select(o.c.action, o.c.status, o.c.payload, o.c.error).where(o.c.conversation_id == cid).order_by(o.c.id))}


@app.get("/api/ops/conversations/{cid}/tms", dependencies=[Depends(ops)])
async def ops_shipment(cid: str):
    """What the TMS itself says about this shipment, to compare with our timeline."""
    try:
        return await agent.Turn(conversation(cid)).tms.shipment(conversation(cid)["awb"])
    except (TMSError, TMSUncertain):
        raise HTTPException(502, "The TMS did not answer. Try again.")


@app.post("/api/ops/conversations/{cid}/{action}")
async def ops_mode(cid: str, action: str, role: str = Depends(ops)):
    if action not in ("takeover", "release", "resolve"):
        raise HTTPException(404, "Not found")
    async with agent.lock(cid):
        conv = conversation(cid)
        check_may_act(role, conv)
        if action == "resolve":
            db.save_conversation(conv, status="resolved", outcome=conv["outcome"] or "human", mode="agent",
                                 resolved_at=conv["resolved_at"] or db.ts())
        else:
            db.save_conversation(conv, mode="human" if action == "takeover" else "agent")
        db.add_event(conv, action, "By ops team")
    return {"ok": True}


@app.post("/api/ops/conversations/{cid}/messages/send")
async def ops_send(cid: str, body: TextIn, role: str = Depends(ops)):
    async with agent.lock(cid):
        conv = conversation(cid)
        check_may_act(role, conv)
        if conv["mode"] != "human":
            raise HTTPException(409, "Take over the conversation first")
        if conv["status"] == "opted_out":
            raise HTTPException(409, "This customer opted out of messages")
        if not body.text.strip():
            raise HTTPException(422, "Write a message first")
        db.add_message(cid, "human", body.text.strip())
        db.add_event(conv, "human_message", "")
        db.save_conversation(conv)
    return {"ok": True}


@app.get("/api/ops/metrics", dependencies=[Depends(ops)])
def metrics():
    c = db.conversations.c
    rows = db.rows(select(c.status, c.outcome, c.tokens, c.created_at, c.resolved_at)
                   .where(c.outcome.is_(None) | c.outcome.not_in(["superseded"])))
    contacted_ids = select(db.events.c.conversation_id).where(db.events.c.kind == "contacted")
    contacted = db.one(select(func.count().label("n")).where(c.id.in_(contacted_ids), c.outcome.is_(None) | (c.outcome != "superseded")))["n"]
    resolved = [r for r in rows if r["status"] == "resolved"]
    rescued = sum(r["outcome"] == "rescued" for r in rows)
    times = [r["resolved_at"] - r["created_at"] for r in resolved if r["resolved_at"]]
    # The client wants first contact within 30 minutes of the failed attempt.
    waits = []
    ev = db.events.c
    for r in db.rows(select(c.ndr, ev.created_at).join_from(db.conversations, db.events, ev.conversation_id == c.id)
                     .where(ev.kind == "contacted")):
        try:
            waits.append(r["created_at"] - datetime.fromisoformat(json.loads(r["ndr"])["attempted_at"]).timestamp())
        except (KeyError, ValueError, TypeError):
            pass
    cost = sum(r["tokens"] or 0 for r in rows) / 1000 * config.settings.llm_inr_per_1k_tokens
    return {"contacted": contacted, "resolved": len(resolved), "rescued": rescued,
            "rescued_pct": round(100 * rescued / contacted, 1) if contacted else None,
            "median_seconds_to_resolve": statistics.median(times) if times else None,
            "contacted_30min_pct": round(100 * sum(w <= 1800 for w in waits) / len(waits), 1) if waits else None,
            "needs_human": sum(r["status"] == "needs_human" for r in rows),
            "llm_cost_per_rescue_inr": round(cost / rescued, 3) if rescued and cost else None}


@app.get("/healthz")
def health():
    db.one(select(func.count()).select_from(db.tenants))
    return {"ok": True}
