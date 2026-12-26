"""The conversation agent. Code decides; the language layer only labels messages.

Customer confirms -> operations stored in the database -> sent to the TMS -> reply.
"""
import asyncio
import json
import logging
import uuid
from datetime import date, timedelta

from sqlalchemy import insert, select, update

from . import config, db, nlu
from .pii import mask
from .texts import SLOT, day, say
from .tms import TMSClient, TMSError, TMSUncertain, tenant_id

log = logging.getLogger("agent")
SLOT_CUTOFF = {"morning": 10, "afternoon": 14, "evening": 18}  # last hour to book a slot for today
# The pincode endpoint returns no city, so use the prefix for the cities Dellivery serves in the pilot data.
CITY_BY_PIN = {"110": "Delhi", "226": "Lucknow", "302": "Jaipur", "400": "Mumbai", "411": "Pune", "500": "Hyderabad",
               "560": "Bengaluru", "600": "Chennai", "641": "Coimbatore", "800": "Patna"}
_locks = {}


def lock(cid):
    return _locks.setdefault(cid, asyncio.Lock())


# ---------- dates ----------

def slot_open(d, slot):
    t = config.now()
    return d != t.date() or t.hour < SLOT_CUTOFF[slot]


def available_days():
    """TMS rule: today to three days ahead in IST, never a Sunday."""
    today = config.now().date()
    days = [today + timedelta(days=i) for i in range(4)]
    return [d for d in days if d.weekday() != 6 and any(slot_open(d, s) for s in nlu.SLOTS)]


def first_slot(d):
    return next((s for s in nlu.SLOTS if slot_open(d, s)), None)


# ---------- starting ----------

def opted_out(tenant, ndr, by_phone=True):
    contacts = [ndr["awb"]] + ([ndr["phone"]] if by_phone and ndr["phone"] else [])
    return db.one(select(db.optouts).where(db.optouts.c.tenant == tenant, db.optouts.c.contact.in_(contacts)))


async def start(api_key, ndr, source):
    """Opens the conversation for an NDR. Repeating the call for an unanswered one returns it."""
    tenant = tenant_id(api_key)
    async with lock(f"{tenant}:{ndr['awb']}"):
        if not db.one(select(db.tenants).where(db.tenants.c.id == tenant)):
            db.run(insert(db.tenants).values(id=tenant, api_key=api_key))
        c = db.conversations.c
        active = db.one(select(db.conversations).where(c.tenant == tenant, c.awb == ndr["awb"], c.status == "open"))
        if active:
            if not db.one(select(db.messages).where(db.messages.c.conversation_id == active["id"],
                                                    db.messages.c.sender == "customer")):
                return active["id"]
            db.run(update(db.conversations).where(c.id == active["id"]).values(status="closed", outcome="superseded"))
        brand = config.settings.brand(ndr["brand"])
        lang = ndr["language"] if ndr["language"] in brand["languages"] else brand["languages"][0]
        blocked = opted_out(tenant, ndr, by_phone=source != "eval")
        t = db.ts()
        conv = dict(id=db.new_id(), tenant=tenant, awb=ndr["awb"], source=source, brand=ndr["brand"],
                    customer_name=ndr["customer_name"], phone=ndr["phone"], reason=ndr["reason"], language=lang,
                    mode="agent", status="opted_out" if blocked else "open", outcome="opted_out" if blocked else None,
                    state=json.dumps({"ask": None, "draft": {}}), ndr=json.dumps(ndr, ensure_ascii=False),
                    created_at=t, updated_at=t)
        db.run(insert(db.conversations).values(**conv))
        conv = db.get_conversation(conv["id"])
        db.add_event(conv, "ndr_received", f"Reason: {ndr['reason']}")
        if blocked:
            db.add_event(conv, "not_contacted", "Customer opted out earlier")
            return conv["id"]
        turn = Turn(conv)
        turn.open()
        turn.finish()
        return conv["id"]


# ---------- one turn ----------

class Turn:
    def __init__(self, conv):
        self.c, self.s, self.d = conv, conv["state"], conv["state"]["draft"]
        self.lang, self.replies, self.changes = conv["language"], [], {}
        self.brand = config.settings.brand(conv["brand"])
        self.tms = TMSClient(db.one(select(db.tenants).where(db.tenants.c.id == conv["tenant"]))["api_key"])

    def say(self, key, **values):
        values = {"brand": self.c["brand"] or {"en": "the seller", "hinglish": "seller", "hi": "विक्रेता", "ta": "விற்பனையாளர்"}[self.lang],
                  "awb": self.c["awb"], "name": (self.c["customer_name"] or "").split(" ")[0], **values}
        self.replies.append(say(self.lang, key, **values).replace(" !", "!"))

    def event(self, kind, detail=""):
        db.add_event(self.c, kind, detail)

    def finish(self):
        for text in self.replies:
            db.add_message(self.c["id"], "agent", text)
        db.save_conversation(self.c, language=self.lang, **self.changes)
        return self.replies

    def allowed(self, action):
        return action in self.brand["allowed_actions"]

    def close(self, status, outcome):
        self.changes.update(status=status, outcome=outcome)
        if status in ("resolved", "closed", "opted_out") and not self.c["resolved_at"]:
            self.changes["resolved_at"] = db.ts()

    def handoff(self, why, key="human"):
        self.changes["status"] = "needs_human"
        self.event("needs_human", why)
        self.say(key)

    def dates(self):
        return ", ".join(day(self.lang, d) for d in available_days())

    def open(self):
        self.say("hello")
        reason = self.c["reason"]
        self.say("open_CASH_only" if reason == "CASH_NOT_READY" and not self.allowed("payment-mode") else f"open_{reason}")
        self.say("stop_hint")
        self.replies = ["\n".join([f"{self.replies[0]} {self.replies[1]}", self.replies[2]])]
        self.s["ask"] = {"WRONG_ADDRESS": "address", "REFUSED": "want", "NOT_ORDERED": "want"}.get(reason, "date")
        self.event("contacted", f"Opening message sent in {self.lang}")

    # ----- asking and proposing -----

    def ask(self, what, key=None, **values):
        self.s["ask"] = what
        self.say(key or f"ask_{what}", **values)

    def ask_date(self):
        self.ask("date", dates=self.dates())

    def needs_address(self):
        return self.s.get("want_address") or (self.c["reason"] == "WRONG_ADDRESS" and not self.s.get("address_done"))

    def summary(self, d=None):
        d, lines = d or self.d, []
        if d.get("line1"):
            city = f"{d['city']} " if d.get("city") and d["city"].lower() not in d["line1"].lower() else ""
            lines.append(say(self.lang, "s_address", line1=d["line1"], city=city, pincode=d["pincode"]))
            if d.get("landmark"):
                lines.append(say(self.lang, "s_landmark", landmark=d["landmark"]))
        if d.get("prepaid"):
            lines.append(say(self.lang, "s_prepaid"))
        if d.get("date"):
            lines.append(say(self.lang, "s_date", date=day(self.lang, date.fromisoformat(d["date"])), slot=SLOT[self.lang][d["slot"]]))
        return "\n".join(lines)

    def propose(self):
        """Asks for whatever is missing, then reads the plan back for a clear yes."""
        d = self.d
        if self.needs_address():
            if not d.get("line1") and not d.get("pincode"):
                return self.ask("address")
            if not d.get("pincode"):
                return self.ask("pincode")
            if not d.get("line1"):
                return self.ask("line1", pincode=d["pincode"])
        days = available_days()
        if not d.get("date"):
            # A new address or payment mode can be saved alone. We never pick a slot for the customer.
            if (d.get("line1") or d.get("prepaid")) and not d.get("slot"):
                return self.ask("confirm", "confirm", summary=self.summary())
            return self.ask_date()
        when = date.fromisoformat(d["date"])
        if d.get("slot") and not slot_open(when, d["slot"]):
            d.pop("slot")
        if when not in days:
            d.pop("date"), d.pop("slot", None)
            return self.ask("date", "bad_date", date=day(self.lang, when), dates=self.dates())
        if not d.get("slot"):  # never guess the time of day
            slots = ", ".join(SLOT[self.lang][s] for s in nlu.SLOTS if slot_open(when, s))
            return self.ask("slot", date=day(self.lang, when), slots=slots)
        self.ask("confirm", "confirm", summary=self.summary())

    # ----- writing to the TMS -----

    def plan(self, action, payload):
        """Stores the intended write. An identical write that is already in place is not repeated."""
        o, c = db.operations.c, db.conversations.c
        last = db.one(select(db.operations).join(db.conversations, c.id == o.conversation_id)
                      .where(c.tenant == self.c["tenant"], o.awb == self.c["awb"], o.action == action,
                             o.status.in_(("pending", "applied"))).order_by(o.id.desc()).limit(1))
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if last and last["payload"] == body:
            self.event("write_skipped", f"{action}: the same change is already recorded")
            return last["id"]
        if last and last["status"] == "pending":
            db.run(update(db.operations).where(o.id == last["id"]).values(status="superseded"))
        t = db.ts()
        done = db.run(insert(db.operations).values(
            conversation_id=self.c["id"], awb=self.c["awb"], action=action, payload=body, idem_key=str(uuid.uuid4()),
            status="pending", attempts=0, created_at=t, updated_at=t))
        self.event("write_planned", action)
        return done.inserted_primary_key[0]

    async def commit(self, ops):
        """Returns applied, pending or failed for the whole set, sent in order."""
        for op_id in ops:
            result = await send_operation(self.c, self.tms, op_id)
            if result != "applied":
                return result
        return "applied"

    async def execute(self):
        d, ops = self.d, []
        if d.get("date"):
            when = date.fromisoformat(d["date"])
            if when not in available_days() or not slot_open(when, d["slot"]):  # time passed since we asked
                return self.propose()
        wanted = (["address"] if d.get("line1") else []) + (["payment-mode"] if d.get("prepaid") else []) + (["reattempt"] if d.get("date") else [])
        if any(not self.allowed(a) for a in wanted):
            return self.handoff("Brand settings do not allow this change", "not_allowed")
        if d.get("line1"):
            ops.append(self.plan("address", {k: d.get(k) or "" for k in ("line1", "landmark", "city", "pincode")}))
        if d.get("prepaid"):
            ops.append(self.plan("payment-mode", {"mode": "prepaid"}))
        if d.get("date"):
            ops.append(self.plan("reattempt", {"date": d["date"], "slot": d["slot"], "note": "Confirmed by customer on chat"}))
        self.s.update(ask=None, address_done=bool(d.get("line1")) or self.s.get("address_done"), want_address=False)
        await self.settle(await self.commit(ops), "done", "rescued")

    async def execute_rto(self):
        if not self.allowed("rto"):
            return self.handoff("Brand settings do not allow automatic RTO", "not_allowed")
        reason = self.s.get("rto_reason") or "refused"
        self.s["ask"] = None
        await self.settle(await self.commit([self.plan("rto", {"reason": reason})]), "rto_done", "rto")

    async def settle(self, result, key, outcome):
        if result == "applied":
            self.say(key, summary=self.summary())
            if outcome == "rescued":
                if self.d.get("prepaid"):
                    self.say("payment_link")
                if not self.d.get("date"):
                    self.ask("optional")
                self.s["applied"] = {**self.s.get("applied", {}), **self.d}
                for k in ("line1", "landmark", "pincode", "city", "prepaid"):
                    self.d.pop(k, None)
            self.close("resolved", outcome)
            self.event("resolved", outcome)
        elif result == "pending":
            self.s["finish"] = [key, outcome]
            self.say("delay")
        else:
            self.handoff("The TMS rejected a change", "failed")

    # ----- understanding a message -----

    async def take_details(self, u):
        """Copies new details into the draft. Returns True if something changed, None if we already replied."""
        d, before = self.d, dict(self.d)
        if u.bad_pincode and not u.pincode:
            if u.line1:
                d.update(line1=u.line1, landmark=u.landmark)
            d.pop("pincode", None)
            self.s["want_address"] = True
            self.event("pincode_checked", "Wrong number of digits")
            self.ask("pincode", "short_pincode", pincode=u.bad_pincode)
            return None
        if u.pincode and u.pincode != d.get("pincode"):
            try:
                ok, city = await self.tms.pincode(u.pincode)
            except TMSUncertain:
                ok, city = None, ""  # the address write will validate it
            self.event("pincode_checked", {True: "Serviceable", False: "Not serviceable", None: "Check unavailable"}[ok])
            if u.line1:
                d.update(line1=u.line1, landmark=u.landmark)
            if ok is False:
                d.pop("pincode", None)
                self.s["want_address"] = True
                self.ask("address", "bad_pincode", pincode=u.pincode)
                return None
            d.update(pincode=u.pincode, city=city or CITY_BY_PIN.get(u.pincode[:3]) or self.c["ndr"].get("city") or "")
        if u.line1:
            d["line1"] = u.line1
        if u.landmark:
            d["landmark"] = u.landmark
        if u.line1 or u.pincode:
            self.s["want_address"] = True
        if "prepaid" in u.intents and self.allowed("payment-mode"):
            d["prepaid"] = True
        if u.date:
            when = date.fromisoformat(u.date)
            if when not in available_days():
                d.pop("date", None)
                d["slot"] = u.slot or d.get("slot")
                self.ask("date", "bad_date", date=day(self.lang, when), dates=self.dates())
                return None
            d["date"] = u.date
        if u.slot:
            if d.get("date") and not slot_open(date.fromisoformat(d["date"]), u.slot):
                self.ask("date", "bad_date", date=f"{day(self.lang, date.fromisoformat(d['date']))}, {SLOT[self.lang][u.slot]}", dates=self.dates())
                d.pop("date")
                return None
            d["slot"] = u.slot
        if u.any_time and (not d.get("date") or not d.get("slot")):
            d["date"] = d.get("date") or available_days()[0].isoformat()
            d["slot"] = d.get("slot") or first_slot(date.fromisoformat(d["date"]))
        return d != before

    async def respond(self, u, text):
        s, has, ask = self.s, u.intents, self.s.get("ask")
        useful = has - {"abuse", "deny", "confirm", "thanks", "question"} or u.date or u.slot or u.line1 or u.pincode
        if "abuse" in has:
            self.event("abuse", "Abusive language")
            if not useful:
                self.say("abuse")
                return self.close("closed", self.c["outcome"] or "abuse")
        if self.c["status"] == "closed":
            self.changes["status"] = "open"
        if "human" in has:
            if "refund" in has:
                self.event("refund_question", "Told the customer we cannot promise this")
                self.say("refund")
            return self.handoff("Customer asked for a person")
        if "received" in has:
            return self.handoff("Customer says the parcel is already received or paid for")
        if self.c["outcome"] == "rto" and (useful or "deny" in has) and "refuse" not in has:
            return self.handoff("Customer changed their mind after the return was confirmed")

        if "address_ok" in has:
            s.update(address_done=True, want_address=False)
            for k in ("line1", "landmark", "pincode", "city"):
                self.d.pop(k, None)
        if "change_address" in has:
            s["want_address"] = True

        # The LLM never has the last word on a write. If the plain wording points the other way, do not act on it.
        keeps = (has | u.rules) & {"reschedule", "deny", "address_ok"} and not u.rules & {"refuse", "not_ordered"}
        if ask == "rto" and keeps:  # a return cannot be undone, so any doubt means we keep the parcel
            has -= {"confirm", "refuse", "not_ordered"}
            has.add("deny")
        if ask == "confirm" and "deny" in u.rules and not u.rules & {"confirm", "reschedule"} and "confirm" in has:
            has.discard("confirm")
            has.add("deny")

        # Refund questions get an honest answer, then the conversation carries on.
        if "refund" in has:
            self.event("refund_question", "Told the customer we cannot promise this")
            self.say("refund")
            if ask not in ("confirm", "rto") and not u.date:
                s["ask"] = "want"

        refusing = has & {"refuse", "not_ordered"} and not u.date
        if refusing and self.c["outcome"] != "rto":
            s["rto_reason"] = "not_ordered" if "not_ordered" in has else s.get("rto_reason") or \
                ("not_ordered" if self.c["reason"] == "NOT_ORDERED" else "refused")
            bare_no = len(text.split()) == 1 and "confirm" not in has
            if ask == "rto" and not bare_no:
                return await self.execute_rto()
            return self.ask("rto")

        changed = await self.take_details(u)
        if changed is None:
            s["unclear"] = 0
            return
        if "prepaid" in has and not self.allowed("payment-mode"):
            return self.handoff("Prepaid is not enabled for this brand", "not_allowed")
        if "other_day" in has and not u.date and not u.slot:
            self.d.pop("date", None)
            return self.ask_date()
        if changed or "change_address" in has:
            s["unclear"] = 0
            return self.propose()
        if "refund" in has:
            return

        if ask == "optional" and has & {"deny", "thanks"}:
            s["ask"] = None
            return self.say("bye")
        if "deny" in has:
            if ask == "want":
                s["rto_reason"] = "not_ordered" if self.c["reason"] == "NOT_ORDERED" else "refused"
                return self.ask("rto")
            if ask == "rto":
                return self.propose() if self.needs_address() or self.d.get("date") else self.ask_date()
            if ask in ("confirm", "slot"):
                return self.say("change_what")
        elif "confirm" in has or u.date or u.slot:
            if ask == "rto":
                return await self.execute_rto()
            if ask == "confirm":
                return await self.execute()
            if ask in ("want", "date", "address", "pincode", "line1", "optional", "slot"):
                return self.propose()
            if self.c["outcome"] == "rescued" and (u.date or u.slot):
                return self.say("already", summary=self.summary(s.get("applied")))
        if "address_ok" in has or "reschedule" in has and ask:
            return self.propose()
        if ask is None:
            if has & {"thanks", "confirm"}:
                return self.say("bye")
            if self.c["outcome"] == "rescued":
                self.say("clarify")
                return self.say("already", summary=self.summary(s.get("applied")))
        s["unclear"] = s.get("unclear", 0) + 1
        if s["unclear"] >= 3:
            s["unclear"] = 0
            return self.handoff("Could not understand three messages in a row")
        self.say("clarify")
        {"rto": lambda: self.ask("rto"), "optional": lambda: self.ask("optional"), "want": lambda: self.say("ask_want")}.get(ask, self.propose)()


async def send_operation(conv, tms, op_id):
    o = db.operations.c
    op = db.one(select(db.operations).where(o.id == op_id))
    if op["status"] == "applied":
        return "applied"
    status, error = "applied", None
    try:
        await tms.write(conv["awb"], op["action"], json.loads(op["payload"]), op["idem_key"])
    except TMSUncertain as e:
        status, error = "pending", str(e)
    except TMSError as e:
        status, error = "failed", str(e)
    db.run(update(db.operations).where(o.id == op_id).values(
        status=status, error=mask(error) if error else None, attempts=op["attempts"] + 1, updated_at=db.ts()))
    kind = {"applied": "write_applied", "pending": "write_retrying", "failed": "write_failed"}[status]
    db.add_event(conv, kind, f"{op['action']}{': ' + error if error else ''}")
    return status


async def handle(cid, text):
    """Processes one customer message and returns the replies once the work is done."""
    async with lock(cid):
        conv = db.get_conversation(cid)
        db.add_message(cid, "customer", text)
        db.add_event(conv, "customer_message", "")
        turn = Turn(conv)
        if conv["status"] == "opted_out" or (conv["mode"] == "human" and not nlu.is_stop(text)):
            db.save_conversation(conv)
            return []
        stop, u = nlu.is_stop(text), None
        if not stop:
            u = await nlu.understand(text, config.now().date(), turn.s.get("ask") in ("address", "line1", "pincode"),
                                     [conv["customer_name"]], turn.s.get("ask") or "nothing")
            turn.changes["tokens"] = (conv["tokens"] or 0) + u.tokens
            stop = "opt_out" in u.intents
        if stop:
            t = db.ts()
            for contact in {conv["awb"], conv["phone"]} - {"", None}:
                if not db.one(select(db.optouts).where(db.optouts.c.tenant == conv["tenant"], db.optouts.c.contact == contact)):
                    db.run(insert(db.optouts).values(tenant=conv["tenant"], contact=contact, created_at=t))
            turn.event("opted_out", "Customer asked us to stop")
            turn.lang = nlu.detect_language(text) if nlu.detect_language(text) in ("hi", "ta", "hinglish") else turn.lang
            await turn.commit([turn.plan("opt-out", {})])  # honoured locally even if this is still pending
            turn.say("stopped")
            turn.close("opted_out", conv["outcome"] or "opted_out")
            return turn.finish()
        if u.language and u.language in turn.brand["languages"]:
            turn.lang = u.language
        await turn.respond(u, text)
        return turn.finish()


async def replay_pending():
    """Re-sends writes whose result is unknown, with their original idempotency key."""
    o = db.operations.c
    due = db.rows(select(db.operations).where(o.status == "pending", o.updated_at < db.ts() - 30).order_by(o.id))
    for cid in dict.fromkeys(op["conversation_id"] for op in due):
        async with lock(cid):
            conv = db.get_conversation(cid)
            turn = Turn(conv)
            ops = db.rows(select(db.operations).where(o.conversation_id == cid, o.status == "pending").order_by(o.id))
            result = await turn.commit([op["id"] for op in ops])
            finish = turn.s.get("finish")
            if finish and result != "pending":
                turn.s.pop("finish")
                if conv["status"] != "opted_out":
                    await turn.settle(result, *finish)
            turn.finish()


def remind_and_hand_over():
    """One reminder, during the day only, then the desk takes over if there is still no reply."""
    if not config.contact_hours():
        return
    c, t, s = db.conversations.c, db.ts(), config.settings
    idle = db.rows(select(db.conversations).where(c.status == "open", c.mode == "agent", c.source != "eval",
                                                  ((c.reminded == 0) & (c.updated_at < t - 60 * s.reminder_minutes))
                                                  | ((c.reminded == 1) & (c.updated_at < t - 60 * s.handoff_minutes)))
                   # Small batches, so a large backlog never keeps live customers waiting.
                   .order_by(c.updated_at).limit(25))
    for row in idle:
        turn = Turn(db.get_conversation(row["id"]))
        if not turn.s.get("ask"):  # nothing to remind about; look again after the next interval
            db.save_conversation(turn.c)
        elif not row["reminded"]:
            turn.say("reminder")
            turn.event("reminder_sent", "")
            turn.changes["reminded"] = 1
            turn.finish()
        else:
            turn.event("needs_human", "No reply after one reminder")
            turn.close("needs_human", "no_reply")
            turn.finish()
