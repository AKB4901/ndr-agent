# Dellivery NDR agent

When a delivery fails, this agent messages the customer, agrees a fix in their language, and writes it to the transport system (TMS). Ops staff watch and take over from a console.

```
TMS (poll or webhook) -> agent -> customer chat (/chat/{id})
                           |  \-> ops console (/)
                           v
              stored operation -> TMS write-back
```

## Try it locally
```bash
pip install -r requirements.txt -r requirements-dev.txt
uvicorn tests.fake_tms:demo --port 9000          # stand-in TMS that fails on purpose

# in a second terminal
TMS_BASE_URL=http://127.0.0.1:9000 TMS_API_KEY=demo OPS_TOKEN=demo \
EVAL_HOOKS_ENABLED=1 CONTACT_HOURS=0-24 uvicorn app.main:app
```
Open http://127.0.0.1:8000 and sign in with `demo`. Pick a shipment and use "Open the customer's chat" to play the customer.

To use the pilot pack's 2,000 events, start the stand-in TMS with `NDR_FILE=path/to/ndr_events.jsonl`.

## Test everything with one command
```bash
python run_all_tests.py                                 # practice TMS, no network or AI quota
python run_all_tests.py --live http://127.0.0.1:8000    # also your running app on the real TMS sandbox
```
The live run creates a fresh sandbox tenant, plays about 110 customers through the two test hooks, and checks each shipment in the TMS. It writes `test-report-live.md`. Set `OPS_TOKEN` in the same terminal to include the console tests. Use `python -m tests.scenarios --live URL --only address` to repeat one group.

Score the sample conversations with:
```bash
python -m evals.run_samples path/to/sample_conversations.jsonl
python -m evals.run_samples evals/paraphrases.jsonl
```
Results are in `docs/testing.md`.

## Use the real sandbox
```bash
python scripts/check_sandbox.py --new-tenant
```
This creates a sandbox tenant, prints the real response shapes, and sends one write twice with the same key. The shipment at the end must show exactly one re-attempt. Settings are listed in `.env.example`; export them or set them on your host.

## Deploy
`render.yaml` and the `Dockerfile` are ready for Render or any Docker host. Use PostgreSQL and **one instance**. The host must not sleep, or reminders and retries will stop.

## How it works
- **Understanding (`app/nlu.py`)**: rules for four languages, refined by an LLM if a key is set. The LLM returns labels only, and unknown values are dropped.
- **Decisions (`app/agent.py`)**: plain code. Every delivery change or return needs a clear yes to a read-back.
- **Replies (`app/texts.py`)**: fixed text in English, Hinglish, Hindi and Tamil.
- **Writes**: each change is stored with an idempotency key before it is sent. If a response is lost, the same key is sent again. If the TMS stays down, the customer is told it is not saved yet and a worker finishes it.
- **Safety**: personal data is masked in logs, events and LLM prompts. STOP is handled in code before anything else.
- **Brands (`app/brands.json`)**: languages and allowed actions. `tone` is stored but does not change replies yet.

## Test hooks
Enabled by `EVAL_HOOKS_ENABLED=1`:
- `POST /api/eval/conversations` with `{"awb", "tms_api_key"}`
- `POST /api/eval/conversations/{id}/messages` with `{"text"}`

## Known limits
- Without an LLM key, unusual wording is often not understood. The agent then writes nothing and hands over after three tries.
- An opt-out covers the phone number, except in test-hook conversations, where it covers the shipment only so that tests do not block each other.
- The TMS docs do not define response fields, so error responses are assumptions. NDR, pincode, re-attempt and shipment responses were checked against the sandbox.
- The pincode endpoint gives no city. It is worked out from the pincode for the ten pilot cities; elsewhere the old city is kept.
- Tamil typed in Latin letters is understood, but answered in Tamil script.
- TMS keys are stored in the database so that writes can be retried. Use an encrypted database.
- An address that the rules do not recognise as one could reach the LLM with only the pincode, phone and name masked.
