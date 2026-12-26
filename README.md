# Dellivery NDR agent

When a delivery fails, this agent messages the customer, agrees a fix in their language, and writes it to the transport system (TMS). Ops staff watch and take over from a console.

- **Live app:** https://ndr-agent.onrender.com
- **Demo video (2 minutes, captions, no sound):** [docs/demo.mp4](docs/demo.mp4)
- **Architecture, data model and trade-offs:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Discovery note:** [docs/discovery.md](docs/discovery.md)
- **Test results:** [docs/testing.md](docs/testing.md)

> This is a demo for a hiring challenge. Customers and orders are made up, and the site is not linked to any brand in the sample data.

[![Demo video: the ops console next to a customer's chat](docs/demo.jpg)](docs/demo.mp4)

The video shows the real app on a local copy, with the pilot pack's data and a practice TMS.

## Test logins
| Where | Login | What it can do |
|---|---|---|
| Ops console, live | Access token `reviewer-demo` | See everything; take over, reply and resolve on sample shipments. It cannot change chats started by the test hooks. |
| Ops console, local | Access token `demo` | Everything |
| Customer chat | None | In the console, open a shipment and click "Open the customer's chat" |

The reviewer token is public on purpose. The team's own token and all API keys are kept in the host's settings.

**Try this:** pick an "Unreachable" shipment, open the customer's chat, and send `kal shaam ko bhej do`, then `haan`. Then click "Check the TMS record" in the console. If the next day is a Sunday, name another day, because the TMS does not deliver on Sundays.

## Setup
You need Python 3.11 or newer.
```bash
pip install -r requirements.txt -r requirements-dev.txt
uvicorn tests.fake_tms:demo --port 9000          # practice TMS that fails on purpose

# in a second terminal
TMS_BASE_URL=http://127.0.0.1:9000 TMS_API_KEY=demo OPS_TOKEN=demo \
EVAL_HOOKS_ENABLED=1 CONTACT_HOURS=0-24 uvicorn app.main:app
```
Open http://127.0.0.1:8000 and sign in with `demo`. In PowerShell, set each value first, for example `$env:OPS_TOKEN="demo"`.

To load the pilot pack's 2,000 events, start the practice TMS with `NDR_FILE=path/to/ndr_events.jsonl`.

**Settings** are listed in [.env.example](.env.example). The app reads them from the environment; it does not load a `.env` file by itself.

**Real sandbox:** `python scripts/check_sandbox.py --new-tenant` creates a sandbox key, prints the real response shapes, and sends one booking twice to prove it is saved once.

**Deploy:** `render.yaml` and the `Dockerfile` are ready for Render. Use PostgreSQL and one instance. The host must not sleep, or reminders and retries stop. The live demo sends first messages at any hour (`CONTACT_HOURS=0-24`) so that reviewers can see it work; the default for real customers is 9:00 to 21:00.

## Test hooks
Enabled by `EVAL_HOOKS_ENABLED=1`:
- `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` returns `{"conversation_id", "messages": [{"text"}]}`
- `POST /api/eval/conversations/{id}/messages` with `{"text"}` returns `{"messages": [{"text"}]}` once any TMS write has finished

## Run the tests
```bash
python run_all_tests.py                                 # practice TMS, no network or AI quota
python run_all_tests.py --live http://127.0.0.1:8000    # also a running app on the real TMS sandbox
```
The live run plays 109 customers through the test hooks and checks each shipment in the TMS. Set `OPS_TOKEN` in the same terminal to include the console tests. To score the pilot pack, add `--samples path/to/sample_conversations.jsonl`.

## Feature status
| Item | Status | Notes |
|---|---|---|
| M1 Discovery note | Done | Conflicts in the kick-off call are listed with our decision |
| M2 TMS integration | Done | Retries, backoff, rate limit, pagination, idempotent writes. Loaded 2,000 real sandbox NDRs |
| M3 Conversation agent | Done | English, Hinglish, Hindi and Tamil; one reminder, then the desk |
| M4 Write-back and timeline | Done | Slot, address, prepaid, return and opt-out, checked on the real sandbox |
| M5 Ops console | Done | Filters, chat, takeover, metrics, live TMS record |
| M6 Safety | Done | Masking, fixed replies, STOP. See the limits below |
| G1 Eval harness and cost | Done | 300 of 300 samples after fixes (293 on the first run), rules only. Cost per rescue covers the LLM only |
| G2 Config per brand | Partly | Languages and allowed actions work. `tone` is stored but does not change replies |
| Bonus: pincode check | Done | Rejects bad and unserved pincodes |
| Bonus: Hindi and Tamil script | Done | Not yet reviewed by native speakers |
| Bonus: voice call | Not built | |

## Known limits
- Without an LLM key, unusual wording is often not understood. The agent then writes nothing and hands over after three tries.
- An address that the rules do not recognise as one could reach the LLM with only the pincode, phone and name masked.
- Tamil typed in Latin letters is understood, but answered in Tamil script.
- The webhook receiver is built and secured, but polling is what has been tested against the real sandbox.
- An opt-out covers the phone number, except in test-hook chats, where it covers the shipment only so that tests do not block each other.
- TMS keys are stored in the database so that writes can be retried. Use an encrypted database.

## AI usage log
**In the product.** Gemini (`gemini-3.5-flash-lite`) labels what a customer wants. It never writes replies or decides on a TMS write by itself. Any OpenAI-compatible model can replace it, and the app also runs without one.

**In building it.** I built this with Claude (Anthropic) as a coding assistant.

| Work | AI's part | My part |
|---|---|---|
| Planning | Proposed the design and order of work from the brief | Chose the scope and what to submit |
| Code and tests | Wrote most of the code, tests and evaluation sets | Ran them on my machine and on the real TMS sandbox, and reported failures |
| Documentation | Drafted the README, architecture and discovery notes | Supplied the brief and pilot pack |
| Demo video | Scripted and recorded the app screens | Checked it before submitting |
| Deployment | Wrote the config and steps | Set up GitHub, Render, keys and the live site |

Mistakes in AI-written work that testing caught:
- The LLM's label caused a wanted parcel to be returned after "no wait, I want it". Code now blocks a return when the plain wording disagrees.
- The first version guessed "morning" when no time was given. It now asks.
- The first version booked a slot after an address change that nobody had asked for. It now saves only the address.
