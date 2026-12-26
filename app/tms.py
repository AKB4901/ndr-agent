"""TMS client: rate limiting, retries with backoff, pagination, tolerant parsing."""
import asyncio
import hashlib
import logging
import random
import time
from collections import deque

import httpx

from .config import settings

log = logging.getLogger("tms")


class TMSError(Exception):
    """The TMS definitely rejected the request. Retrying will not help."""

    def __init__(self, status, body=""):
        super().__init__(f"TMS returned {status}: {body[:200]}")
        self.status = status


class TMSUncertain(Exception):
    """We do not know whether the request took effect. Replay it with the same key."""


class RateLimiter:
    """Sliding one-minute window. Background work leaves room for live customers."""

    def __init__(self, limit, window=60.0, reserve=10):
        self.limit, self.window, self.reserve = limit, window, reserve
        self.calls, self.blocked_until = deque(), 0.0

    async def acquire(self, background=False):
        limit = max(1, self.limit - (self.reserve if background else 0))
        while True:
            t = time.monotonic()
            while self.calls and t - self.calls[0] >= self.window:
                self.calls.popleft()
            wait = self.blocked_until - t
            if len(self.calls) >= limit:
                wait = max(wait, self.window - (t - self.calls[len(self.calls) - limit]))
            if wait <= 0:
                self.calls.append(t)
                return
            await asyncio.sleep(wait + 0.01)

    def block(self, seconds):
        self.blocked_until = max(self.blocked_until, time.monotonic() + seconds)


def tenant_id(api_key):
    return hashlib.sha256(api_key.encode()).hexdigest()[:16]


class TMSClient:
    transport = None  # tests plug in an in-process TMS here
    _limiters = {}

    def __init__(self, api_key, background=False):
        self.api_key, self.background = api_key, background
        self.limiter = self._limiters.setdefault(tenant_id(api_key), RateLimiter(settings.tms_rpm))

    async def request(self, method, path, *, params=None, body=None, key=None):
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if key:
            headers["Idempotency-Key"] = key
        uncertain, last = False, ""
        async with httpx.AsyncClient(base_url=settings.tms_base_url, timeout=settings.tms_timeout,
                                     transport=self.transport) as http:
            for attempt in range(settings.tms_attempts):
                await self.limiter.acquire(self.background)
                delay = settings.tms_backoff * 2 ** attempt * random.uniform(0.7, 1.3)
                try:
                    r = await http.request(method, path, params=params, json=body, headers=headers)
                except httpx.TransportError as e:
                    uncertain, last = True, type(e).__name__
                else:
                    if r.status_code < 300:
                        try:
                            return r.json()
                        except ValueError:
                            # A write that succeeded with an unreadable body still succeeded.
                            if method != "GET":
                                return {}
                            uncertain, last = True, "invalid JSON"
                    elif r.status_code == 429:
                        last = "429"
                        try:
                            retry_after = float(r.headers.get("Retry-After", 2))
                        except ValueError:
                            retry_after = 5
                        self.limiter.block(min(retry_after, 60))
                        delay = 0
                    elif r.status_code >= 500 or r.status_code == 408:
                        uncertain, last = True, str(r.status_code)
                    elif r.status_code == 409 and uncertain and key:
                        return {}  # our earlier attempt landed and only its response was lost
                    else:
                        raise TMSError(r.status_code, r.text)
                log.info("%s attempt %s failed (%s)", method, attempt + 1, last)
                if attempt + 1 < settings.tms_attempts:
                    await asyncio.sleep(min(delay, 8))
        raise TMSUncertain(last)

    async def list_ndrs(self, status="open", per_page=50):
        page, seen = 1, set()
        while page and page not in seen:
            seen.add(page)
            data = await self.request("GET", "/v1/ndr", params={"status": status, "page": page, "per_page": per_page})
            for item in _items(data):
                yield normalise_ndr(item)
            page = data.get("next_page") if isinstance(data, dict) else None

    async def get_ndr(self, awb):
        data = await self.request("GET", "/v1/ndr", params={"awb": awb})
        found = [normalise_ndr(i) for i in _items(data)]
        found = [n for n in found if n["awb"] == awb]
        # Prefer an open NDR; the same shipment can have older closed ones.
        found.sort(key=lambda n: str(n["raw"].get("status", "")).lower() == "open")
        return found[-1] if found else None

    async def shipment(self, awb):
        return await self.request("GET", f"/v1/shipments/{awb}")

    async def pincode(self, pin):
        """Returns (serviceable, city). serviceable is None if the TMS does not say."""
        try:
            data = await self.request("GET", f"/v1/pincodes/{pin}")
        except TMSError as e:
            if e.status in (400, 404, 422):
                return False, ""
            raise
        data = data.get("data", data) if isinstance(data, dict) else {}
        flags = [v for k, v in data.items() if "serviceab" in k.lower()]
        return (bool(flags[0]) if flags else None), data.get("city") or ""

    async def write(self, awb, action, payload, key):
        return await self.request("POST", f"/v1/shipments/{awb}/{action}", body=payload, key=key)


def _items(data):
    if isinstance(data, list):
        return data
    for name in ("items", "data", "results", "ndrs", "ndr", "events"):
        value = data.get(name)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return [value]
    return [data] if data.get("awb") else []


def normalise_reason(raw):
    r = str(raw or "").lower().replace("-", "_").replace(" ", "_")
    if any(w in r for w in ("address", "addr", "pincode", "landmark")):
        return "WRONG_ADDRESS"
    if any(w in r for w in ("not_order", "fake", "did_not", "didnt", "never_order")):
        return "NOT_ORDERED"
    if any(w in r for w in ("cash", "cod", "payment", "money")):
        return "CASH_NOT_READY"
    if "future" in r:
        return "FUTURE_DELIVERY"
    if any(w in r for w in ("refus", "reject", "cancel")):
        return "REFUSED"
    return "UNREACHABLE"


def normalise_language(raw, city=""):
    """The feed often has no language. Then we open in the one most common in that city."""
    r, city = str(raw or "").lower(), str(city).lower()
    if not r:
        if city in ("chennai", "coimbatore"):
            return "ta"
        return "hinglish" if city in ("delhi", "lucknow", "patna", "jaipur", "mumbai") else "en"
    if r.startswith("hing") or r in ("hi-latn", "hi_latn"):
        return "hinglish"
    if r.startswith("ta"):
        return "ta"
    if r.startswith("hi"):
        return "hi"
    return "en"


def normalise_ndr(item):
    """The docs do not define the response fields, so accept the common spellings."""
    nested = [item] + [item[k] for k in ("customer", "shipment", "order") if isinstance(item.get(k), dict)]

    def pick(*names):
        for source in nested:
            for n in names:
                if source.get(n) not in (None, "", {}):
                    return source[n]
        return ""

    customer, address = item.get("customer"), pick("address", "delivery_address", "customer_address")
    city = address.get("city", "") if isinstance(address, dict) else pick("city")
    brand = pick("brand", "brand_name", "merchant")
    reason = normalise_reason(pick("reason_code", "reason", "ndr_reason", "failure_reason"))
    remark = str(pick("courier_remark"))
    if reason == "REFUSED" and "not ordered" in remark.lower():
        reason = "NOT_ORDERED"
    return {
        "awb": str(pick("awb", "awb_number", "tracking_number")),
        "reason": reason, "remark": remark, "attempted_at": pick("attempted_at"), "ndr_id": pick("ndr_id"),
        "language": normalise_language(pick("preferred_language", "language", "lang"), city),
        "customer_name": pick("customer_name", "name") if not isinstance(customer, str) else customer,
        "phone": str(pick("customer_phone", "phone", "mobile")),
        "brand": brand.get("name", "") if isinstance(brand, dict) else str(brand),
        "city": city, "raw": item,
    }
