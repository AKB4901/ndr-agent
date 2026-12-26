"""Checks our assumptions against the real TMS sandbox and prints the real response shapes.

    TMS_API_KEY=... python scripts/check_sandbox.py      uses your key
    python scripts/check_sandbox.py --new-tenant         creates a sandbox tenant first

It creates test NDRs in that sandbox tenant and books one delivery.
"""
import asyncio
import json
import os
import sys
import uuid
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from app import config  # noqa: E402
from app.tms import TMSClient, TMSError  # noqa: E402


def show(title, data):
    print(f"\n== {title}\n{json.dumps(data, indent=2, ensure_ascii=False)[:1800]}")


async def main():
    key = config.settings.tms_api_key
    if "--new-tenant" in sys.argv:
        made = await TMSClient("none").request("POST", "/v1/sandbox/tenants", body={"name": "ndr-agent"}, key=str(uuid.uuid4()))
        show("New tenant (save the key in .env, never in git)", made)
        key = next((v for k, v in {**made, **(made.get("data") or {})}.items() if "key" in k.lower()), "")
    if not key:
        sys.exit("Set TMS_API_KEY or pass --new-tenant")
    tms = TMSClient(key)
    show("NDR list, page 1", await tms.request("GET", "/v1/ndr", params={"status": "open", "per_page": 3}))
    reason = os.getenv("REASON_CODE", "CUSTOMER_UNREACHABLE")
    try:
        made = await tms.request("POST", "/v1/sandbox/ndr", key=str(uuid.uuid4()),
                                 body={"reason_code": reason, "language": "en", "customer_name": "Test Customer"})
    except TMSError as e:
        sys.exit(f"\nCould not create an NDR: {e}\nIf the reason code is wrong, set REASON_CODE to one from the list above.")
    show("New NDR", made)
    from app.tms import normalise_ndr
    awb = normalise_ndr(made.get("data") or made.get("ndr") or made)["awb"]
    show("How we read it", {k: v for k, v in (await tms.get_ndr(awb)).items() if k != "raw"})
    show("Pincode 560001", await tms.request("GET", "/v1/pincodes/560001"))
    day = config.now().date() + timedelta(days=1)
    day += timedelta(days=day.weekday() == 6)
    body, same = {"date": day.isoformat(), "slot": "evening", "note": "sandbox check"}, str(uuid.uuid4())
    show("Re-attempt, first send", await tms.write(awb, "reattempt", body, same))
    show("Re-attempt, same Idempotency-Key", await tms.write(awb, "reattempt", body, same))
    show("Shipment: there must be exactly ONE re-attempt below", await tms.shipment(awb))


asyncio.run(main())
