"""An in-memory TMS that follows the published docs and fails like the real sandbox.

It is a stand-in, not a copy: the docs do not define response fields.
Run it for local demos with: uvicorn tests.fake_tms:demo --port 9000
"""
import json
import os
import random
from datetime import date, timedelta

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response


class FakeTMS:
    def __init__(self, today, seed=1):
        self.today, self.rng = today, random.Random(seed)
        self.ndrs, self.applied, self.keys, self.rejected = {}, [], {}, []
        self.error_rate = self.lose_rate = 0.0
        self.lose_next = 0      # apply the write, then drop the response
        self.requests = 0
        self.limit_next = 0

    def add(self, awb, reason="CUSTOMER_UNREACHABLE", language="en", name="Asha Rao", **extra):
        self.ndrs[awb] = {"awb": awb, "reason_code": reason, "ndr_id": "N" + awb,
                          "courier_remark": "", "attempted_at": "2026-12-23T05:10:00.000Z", "attempt_no": 1,
                          "customer": {"name": name, "phone": "9876543210", "preferred_language": language},
                          "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
                          "brand": "Kavya Home", "status": "open", **extra}
        return awb

    def writes(self, awb, action=None):
        return [(a, p) for w, a, p in self.applied if w == awb and (action is None or a == action)]

    def shipment(self, awb):
        """Same shape as the real sandbox returned on 25 December 2026."""
        n = self.ndrs.get(awb, {})
        s = {"awb": awb, "status": "NDR", "payment_mode": "COD", "address": dict(n.get("address") or {}), "next_attempt": None,
             "opted_out": False, "timeline": [{"event": "DELIVERY_FAILED", "detail": n.get("reason_code")}]}
        for action, p in self.writes(awb):
            if action == "reattempt":
                s.update(status="REATTEMPT_SCHEDULED", next_attempt={"date": p["date"], "slot": p["slot"]})
            elif action == "address":
                s["address"] = p
            elif action == "payment-mode":
                s["payment_mode"] = "PREPAID_PENDING"  # until the customer pays
            elif action == "rto":
                s.update(status="RTO", next_attempt=None)
            else:
                s["opted_out"] = True
            s["timeline"].append({"event": "REATTEMPT_SCHEDULED" if action == "reattempt" else action.upper(), "detail": str(p)})
        return s

    def respond(self, method, path, params, body, key):
        """Returns (status, json, headers), or None when the response is lost."""
        self.requests += 1
        if self.limit_next:
            self.limit_next -= 1
            return 429, {"error": "rate_limited"}, {"Retry-After": "0"}
        if self.rng.random() < self.error_rate:
            return 500, {"error": "flaky"}, {}
        parts = path.strip("/").split("/")[1:]
        if method == "GET" and parts[0] == "ndr":
            if params.get("awb"):
                n = self.ndrs.get(params["awb"])
                return 200, {"data": [n] if n else [], "next_page": None}, {}
            page, per = int(params.get("page", 1)), int(params.get("per_page", 50))
            all_items = list(self.ndrs.values())
            more = page * per < len(all_items)
            return 200, {"data": all_items[(page - 1) * per:page * per], "next_page": page + 1 if more else None}, {}
        if method == "GET" and parts[0] == "pincodes":
            return 200, {"pincode": parts[1], "valid": True, "serviceable": not parts[1].startswith("999") and parts[1] != "560001"}, {}
        if method == "GET":
            return 200, self.shipment(parts[1]), {}
        if parts[0] == "sandbox":
            if parts[1] == "tenants":
                return 201, {"api_key": "demo-key"}, {}
            awb = self.add(f"SBX{len(self.ndrs)}", body["reason_code"], body["language"], body["customer_name"])
            return 201, self.ndrs[awb], {}
        awb, action = parts[1], parts[2]
        if key in self.keys:
            return 200, self.keys[key], {}
        if action == "reattempt":
            d = date.fromisoformat(body["date"])
            if not self.today <= d <= self.today + timedelta(days=3) or d.weekday() == 6:
                self.rejected.append((awb, body))
                return 422, {"error": "bad_date"}, {}
        self.applied.append((awb, action, body))
        self.keys[key] = {"ok": True}
        if self.lose_next or self.rng.random() < self.lose_rate:
            self.lose_next = max(0, self.lose_next - 1)
            return None
        return 200, {"ok": True}, {}

    def transport(self):
        async def handler(request):
            if request.headers.get("Authorization") == "Bearer wrong-key":
                return httpx.Response(401, json={"error": "unauthorized"})
            out = self.respond(request.method, request.url.path, dict(request.url.params),
                               json.loads(request.content or b"null"), request.headers.get("Idempotency-Key"))
            if out is None:
                raise httpx.ReadTimeout("response lost", request=request)
            return httpx.Response(out[0], json=out[1], headers=out[2])
        return httpx.MockTransport(handler)


def make_demo():
    from app.config import now
    tms = FakeTMS(now().date())
    tms.error_rate, tms.lose_rate = 0.1, 0.2
    names = ["Asha Rao", "Vikram Singh", "Priya Nair", "Imran Khan", "Meena Kumar", "Arjun Das"]
    reasons = ["CUSTOMER_UNREACHABLE", "WRONG_ADDRESS", "NOT_ORDERED", "REFUSED", "CASH_NOT_READY"]
    if os.getenv("NDR_FILE"):  # the pilot pack's ndr_events.jsonl
        with open(os.environ["NDR_FILE"], encoding="utf-8") as f:
            tms.ndrs = {n["awb"]: n for n in map(json.loads, f)}
        names = []
    for i in range(60 if names else 0):
        tms.add(f"DEMO{1000 + i}", reasons[i % 5], ["en", "hinglish", "hi", "ta"][i % 4], names[i % 6])
    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def every(path: str, request: Request):
        raw = await request.body()
        out = tms.respond(request.method, "/" + path, dict(request.query_params), await request.json() if raw else None,
                          request.headers.get("Idempotency-Key"))
        return Response(status_code=504) if out is None else JSONResponse(out[1], out[0], out[2])
    return app


demo = make_demo()
