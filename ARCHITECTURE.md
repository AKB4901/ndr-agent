# Architecture

**The main idea:** the LLM labels what the customer means, and ordinary code decides what to do. Every reply is fixed text, and nothing that changes a delivery is written without a clear yes from the customer.

## Diagram
```mermaid
flowchart LR
    TMS[(TMS API)]
    subgraph App["One FastAPI process"]
        Poll["Poller and webhook"]
        Agent["Conversation agent"]
        NLU["Understanding: rules, then LLM"]
        Client["TMS client: rate limit, retries"]
        Worker["Worker: replays and reminders"]
        API["Console and chat API"]
    end
    LLM["LLM, masked text only"]
    DB[(PostgreSQL)]
    Customer["Customer chat"]
    Ops["Ops console"]
    Tests["Test hooks"]

    TMS -->|failed deliveries| Poll
    Poll --> Agent
    Customer <--> API
    Ops <--> API
    API --> Agent
    Tests --> Agent
    Agent --> NLU
    NLU -.-> LLM
    Agent <--> DB
    Agent --> Client
    Worker --> Client
    Worker <--> DB
    Client -->|idempotent writes| TMS
```

## Where things live
| File | Job |
|---|---|
| `app/tms.py` | TMS client: one rate limiter per key, retries with backoff, pagination |
| `app/nlu.py` | Turns a message into labels, dates, slots and address parts |
| `app/agent.py` | All decisions: what to ask, when to write, when to hand over |
| `app/texts.py` | Every sentence the agent can say, in four languages |
| `app/pii.py` | Masks personal data for the LLM, logs and events |
| `app/main.py` | Test hooks, chat, console, webhook and background jobs |
| `app/db.py` | Tables |

## One conversation
1. A failed delivery arrives, and the agent opens a chat that fits the reason.
2. STOP is checked in code before anything else.
3. Rules read the message. If an LLM is configured, it refines the labels, except for plain yes or no replies and recognised addresses.
4. Code checks the date, slot and pincode, then reads the plan back.
5. On a yes, the write is stored, sent and confirmed to the customer.

## A write that cannot double-book
```mermaid
sequenceDiagram
    participant C as Customer
    participant A as Agent
    participant D as Database
    participant T as TMS
    C->>A: yes
    A->>D: Store the write with a new idempotency key
    A->>T: Send the write with the key
    T--xA: Saved, but the response is lost
    A->>T: Send again with the same key
    T-->>A: Already saved
    A->>D: Mark as applied
    A-->>C: Done
```
If the TMS stays down, the customer is told the change is not saved yet. A worker keeps sending the same key, even after a restart, and then confirms.

Other guards:
- One lock per conversation, so two quick replies cannot act at the same moment.
- An identical change that is already saved is skipped.
- A newer choice replaces an older one that is still waiting.

## Data model
```mermaid
erDiagram
    tenants ||--o{ conversations : "has"
    tenants ||--o{ optouts : "has"
    conversations ||--o{ messages : "contains"
    conversations ||--o{ events : "records"
    conversations ||--o{ operations : "plans"
```

| Table | Holds | Key fields |
|---|---|---|
| `tenants` | One row per TMS key | `id` (hash of the key), `api_key` |
| `conversations` | One chat about one failed delivery | `awb`, `reason`, `language`, `mode` (agent or human), `status`, `outcome`, `state` |
| `messages` | What was said | `sender` (customer, agent, human), `text` |
| `events` | The shipment timeline, masked | `kind`, `detail`, `created_at` |
| `operations` | Every intended TMS write | `action`, `payload`, `idem_key` (unique), `status` (pending, applied, failed, superseded) |
| `optouts` | Who asked us to stop | `tenant`, `contact` |

These links are kept by the application, not by database foreign keys.

## Trade-offs
| Decision | What we gain | What we give up |
|---|---|---|
| Fixed replies instead of LLM-written ones | The agent cannot offer a refund or discount | Less natural conversation |
| Confirm before every delivery change or return | Far fewer wrong bookings | One extra message |
| Code can overrule the LLM on returns | A misread message cannot send back a wanted parcel | Sometimes the agent asks again |
| Rules first, LLM optional | Works during an LLM outage or quota limit | Two systems to maintain |
| Polling as the main feed | Survives dropped webhook events | Uses part of the 30 requests a minute |
| A new address is saved without a slot | We never book a time nobody asked for | A second question if they want a day |
| One process with in-memory locks and limiter | Simple, and enough for a pilot | Cannot run two copies |

## To scale beyond a pilot
- Move the locks and the rate limiter to Redis, then run several copies.
- Put polling and replays in their own service.
- Replace the web chat with WhatsApp, using approved templates.
- Encrypt TMS keys, set a retention period for messages, and add named logins for the desk.
