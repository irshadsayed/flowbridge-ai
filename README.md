# FlowBridge AI – Integration & Automation Platform

A small, production-style **integration and automation backend** built with Python and FastAPI. It simulates what an
e-commerce integration team builds every day: take an order from a shop, call partner APIs (payment, shipping),
react to webhooks, heal itself when a partner is down, and keep a complete audit trail.

> **Honest scope.** This is a portfolio / learning project. It has **not** been deployed to production, and the
> payment and carrier APIs are **simulated** (they ship inside this repo under `/mock`). The code is written the way
> I would structure a real integration service: retries, idempotency, signed webhooks, structured logging, tests.

---

## What it demonstrates

| Area | What is implemented |
|---|---|
| **REST API integration** | A dedicated partner API client with timeouts, retry + exponential backoff for transient errors (network, 429, 5xx), no retries for permanent 4xx errors, and idempotency keys so a retry can never double-charge |
| **Webhooks** | HMAC-SHA256 signature verification on the raw body, idempotent processing by `event_id`, graceful handling of unknown orders / out-of-order events |
| **Order workflow** | Explicit state machine (`pending → processing → paid → shipped → delivered`, plus `cancelled` / `failed`) with an append-only audit trail |
| **Background automation** | Orders are processed asynchronously (`202 Accepted`); a scheduled job retries stuck orders, re-attempts shipments, flags orders needing attention and warns on low stock |
| **Data layer** | SQLite + SQLAlchemy 2.0, full CRUD for products and orders, money as integer cents, atomic stock reservation, optimistic locking |
| **Validation & errors** | Pydantic v2 validation; every error uses one JSON shape with a stable `code` and a `request_id` |
| **Observability** | Structured JSON logs with a per-request correlation id that also follows the request into background work |
| **Optional LLM** | Customer-friendly status messages via the Anthropic API (key from environment). Falls back to a template when no key is set or the call fails. PII is not sent to the model |
| **Testing** | 58 pytest tests, including failure injection (partner outages, declined payments, forged webhooks, concurrent workers) |

---

## Architecture

```mermaid
flowchart LR
    Shop[Shop / client] -->|POST /orders| API[FastAPI routers]
    Carrier[Carrier] -->|signed webhook| API
    API --> CRUD[crud.py<br/>SQLAlchemy]
    API -->|BackgroundTasks| WF[Order workflow<br/>state machine]
    Sched[Scheduler loop<br/>every N seconds] --> AUTO[Automation job]
    AUTO --> WF
    WF --> CRUD
    WF --> CLIENT[Partner API client<br/>retry + idempotency]
    CLIENT -->|HTTP| PAY[(Payment API<br/>simulated)]
    CLIENT -->|HTTP| SHIP[(Shipping API<br/>simulated)]
    CRUD --> DB[(SQLite)]
    API --> LLM[Message generator<br/>LLM or template]
```

### Order lifecycle

```mermaid
stateDiagram-v2
    [*] --> pending: POST /orders
    pending --> processing: stock reserved
    pending --> cancelled: cancel
    processing --> paid: payment captured
    processing --> failed: declined / out of stock / retries exhausted
    paid --> shipped: shipment created
    paid --> cancelled: cancel (refund + restock)
    shipped --> delivered: carrier webhook
```

### Project structure

```
flowbridge-ai/
├── app/
│   ├── main.py                  # ASGI entry point
│   ├── factory.py               # create_app(): wires everything together (also used by tests)
│   ├── config.py                # settings from environment / .env
│   ├── database.py  models.py   # SQLAlchemy engine + tables
│   ├── schemas.py               # Pydantic request/response models + validation
│   ├── crud.py                  # plain database operations
│   ├── errors.py  exceptions.py # consistent error responses
│   ├── logging_config.py        # JSON logging + request id
│   ├── webhook_security.py      # HMAC sign / verify
│   ├── dependencies.py          # shared container + FastAPI dependencies
│   ├── routers/                 # HTTP layer only: health, products, orders, webhooks, automation
│   ├── services/
│   │   ├── order_workflow.py    # state machine + business rules
│   │   ├── webhooks.py          # webhook handling logic
│   │   ├── automation.py        # periodic self-healing job
│   │   ├── llm.py               # optional LLM message generation
│   │   └── tasks.py             # background task entry points
│   └── integrations/
│       ├── client.py            # partner REST client (retries, idempotency)
│       └── mock_services.py     # simulated payment + carrier APIs
├── tests/                       # pytest suite
├── scripts/demo.py              # end-to-end demo against a running server
├── .env.example  .gitignore  requirements.txt
└── .github/workflows/ci.yml     # runs the tests on every push
```

The layers are deliberately thin and separate: **routers** know HTTP, **services** know business rules, **crud**
knows the database, **integrations** know partner APIs. That is why each can be tested on its own.

---

## Quick start

Requires Python 3.11+.

```bash
git clone https://github.com/<your-username>/flowbridge-ai.git
cd flowbridge-ai

python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env               # Windows: copy .env.example .env
uvicorn app.main:app --reload
```

Open **http://127.0.0.1:8000/docs** for the interactive Swagger UI.

Run the end-to-end demo in a second terminal (server must be running):

```bash
python scripts/demo.py
```

Run the tests:

```bash
pytest
```

> The default `EXTERNAL_API_BASE_URL` points at the simulated partner APIs on `127.0.0.1:8000`. If you run
> uvicorn on another port, update that variable in `.env`.

### Configuration

All settings are environment variables (see [`.env.example`](.env.example)). Nothing secret is committed.

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./flowbridge.db` | SQLite database file |
| `WEBHOOK_SECRET` | placeholder | Shared secret for webhook HMAC signatures. **Set your own** |
| `EXTERNAL_API_BASE_URL` | `http://127.0.0.1:8000/mock` | Partner API base URL |
| `EXTERNAL_API_MAX_ATTEMPTS` / `_BACKOFF_SECONDS` / `_TIMEOUT_SECONDS` | `3` / `0.5` / `5` | Retry and timeout behaviour |
| `AUTOMATION_ENABLED` / `AUTOMATION_INTERVAL_SECONDS` | `true` / `60` | Background scheduler |
| `STALE_ORDER_MINUTES` | `15` | How long an order must sit untouched before automation retries it |
| `MAX_ORDER_ATTEMPTS` | `3` | Processing/shipping retries before giving up / flagging |
| `LOG_LEVEL` / `LOG_FORMAT` | `INFO` / `json` | Use `LOG_FORMAT=console` for readable logs while developing |
| `LLM_PROVIDER` | `none` | `none` or `anthropic` |
| `ANTHROPIC_API_KEY` | empty | Only needed if `LLM_PROVIDER=anthropic` |
| `LLM_MODEL` | `claude-sonnet-5-5` | Model name (check your account for available models) |

---

## API endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/health` | Liveness + database check |
| POST / GET | `/products` | Create / list products |
| GET / PATCH / DELETE | `/products/{id}` | Read / update / delete a product |
| POST | `/orders` | Submit an order → **202 Accepted**, processed in the background |
| GET | `/orders?status=&limit=&offset=` | List orders (filter + pagination) |
| GET / PATCH / DELETE | `/orders/{id}` | Read (with audit trail) / edit customer details / delete a cancelled or failed order |
| POST | `/orders/{id}/cancel` | Cancel an order (refunds a paid one and returns stock) |
| GET | `/orders/{id}/customer-message` | Friendly status text (LLM if configured, template otherwise) |
| POST | `/webhooks/carrier` | Signed carrier / shop events |
| GET | `/webhooks/events` | Recently received webhook events |
| POST | `/automation/run?min_age_seconds=` | Run one automation cycle now |
| POST | `/mock/...` | Simulated payment and shipping partner APIs |

Money is in **integer cents** (`price_cents: 4999` = 49.99).

### Examples

```bash
# 1. Create products
curl -X POST localhost:8000/products -H "Content-Type: application/json" \
  -d '{"sku":"KEYB-001","name":"Mechanical Keyboard","price_cents":4999,"stock":50}'
curl -X POST localhost:8000/products -H "Content-Type: application/json" \
  -d '{"sku":"MOUS-002","name":"Wireless Mouse","price_cents":1999,"stock":50}'

# 2. Submit an order (answers 202 immediately; processing happens in the background)
curl -X POST localhost:8000/orders -H "Content-Type: application/json" -d '{
  "external_id": "SHOP-1001",
  "customer_name": "Alice Smith",
  "customer_email": "alice@example.com",
  "items": [{"sku": "KEYB-001", "quantity": 2}, {"sku": "MOUS-002", "quantity": 1}]
}'

# 3. Look at the result and its audit trail
curl localhost:8000/orders/1

# 4. Send a signed webhook (use the same secret as WEBHOOK_SECRET in your .env)
BODY='{"event_id":"evt-1001","event_type":"shipment.delivered","data":{"order_ref":"SHOP-1001"}}'
SIG="sha256=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$WEBHOOK_SECRET" | sed 's/^.* //')"
curl -X POST localhost:8000/webhooks/carrier \
  -H "Content-Type: application/json" -H "X-Signature: $SIG" -d "$BODY"
```

Typical error response (always the same shape):

```json
{"error": {"code": "insufficient_stock", "message": "Not enough stock",
           "details": [{"sku": "KEYB-001", "requested": 51, "available": 48}],
           "request_id": "0d6c1f5e4b0a4c0e8d1c2a7f9b3e5a11"}}
```

### Trying the failure scenarios

The simulated partners react to the customer e-mail **domain**, so you can trigger failures on demand:

| E-mail domain | What happens |
|---|---|
| `@example.com` (anything else) | Everything succeeds |
| `@decline.test` | Payment declined → order `failed`, stock returned |
| `@flaky.test` | Partner returns 503 twice, then works → the client's retries recover it |
| `@outage.test` | Partner is down for a whole retry cycle → order waits; `POST /automation/run?min_age_seconds=0` recovers it (payment first, then shipment) |

### Demo output

Real output of `python scripts/demo.py` (abridged):

```
=== A. Happy path: accepted (202) immediately, processed in the background
  POST /orders -> 202 (status in response: pending)
  order DEMO-2287C2-A: status=shipped tracking=TRK-F77809C5F3

=== B. Declined payment (customer e-mail @decline.test)
  order DEMO-2287C2-B: status=failed failure_reason=payment_declined

=== D. Partner outage (@outage.test): order waits, then the automation job recovers it
  order DEMO-2287C2-D: status=processing failure_reason=payment_service_unavailable
  POST /automation/run?min_age_seconds=0   (cycle 1)
  order DEMO-2287C2-D: status=paid failure_reason=shipping_unavailable
  POST /automation/run?min_age_seconds=0   (cycle 2)
  order DEMO-2287C2-D: status=shipped tracking=TRK-D3BCA41EB0

=== E. Webhooks
  valid signature   -> 200 processed (order now: delivered)
  same event again  -> 200 duplicate  (idempotent)
  forged signature  -> 401 invalid_webhook_signature
```

Structured log line (one JSON object per line; the `request_id` follows the request into background work):

```json
{"timestamp": "2026-12-08T21:21:09.459644+00:00", "level": "INFO", "logger": "app.services.order_workflow",
 "message": "order_status_changed", "request_id": "7973c4d4baa64a99a6463d46cc66c404",
 "order_id": 1, "order_ref": "DEMO-2287C2-A", "from_status": "pending", "to_status": "processing"}
```

---

## Design decisions

- **202 Accepted + background processing.** A shop should not wait for payment and shipping calls. The order is
  validated and stored first, then processed asynchronously. If processing crashes or a partner is down, the order
  is still safely stored and the automation job picks it up later.
- **Idempotency everywhere.** Duplicate orders are rejected (`external_id` is unique), duplicate webhooks are
  ignored (`event_id` is unique), and partner calls carry an `Idempotency-Key`. Networks fail and senders retry; the
  system must give the same result when an operation is repeated.
- **Retry only what can succeed.** 5xx / 429 / timeouts are retried with exponential backoff. A declined card (402)
  or a validation error (422) will never succeed on retry, so it is not retried.
- **Explicit state machine.** All status changes go through one function that checks a table of allowed
  transitions and writes an audit event. Illegal changes (for example `delivered` for an order that was never shipped)
  are rejected instead of corrupting data.
- **Optimistic locking.** The order row has a `version` column. If two workers (say the original background task
  and the automation job) work on the same order, the second one to write fails with a conflict instead of
  overwriting the first. I found this while running the demo against a live server and added a regression test.
- **Atomic stock reservation.** `UPDATE ... SET stock = stock - n WHERE stock >= n` cannot oversell, even with
  concurrent requests.
- **Signed webhooks.** The signature is verified over the **raw request bytes** with a constant-time comparison before
  anything is parsed or stored.
- **Money as integer cents** (no floating-point rounding), and **price/name snapshots** on order items so history
  does not change when the catalogue does.
- **App factory + dependency container.** `create_app()` receives its settings and partner transport, so tests
  run against a fresh temporary database and a fake partner with no network and no sleeping.
- **LLM is optional and isolated.** It only generates friendly text. The workflow never depends on it, only
  non-sensitive facts are sent, and any failure falls back to a template.

## Known limitations / next steps

This is intentionally a compact demonstration, not a finished product:

- No authentication on the management endpoints (an API key or OAuth would be the first addition).
- SQLite and an in-process scheduler are fine for a demo; a real deployment would use PostgreSQL, Alembic
  migrations and a proper queue/worker (Celery, RQ, or a cloud queue).
- Webhooks are processed inline; at higher volume they would be queued. Replay protection (a signed timestamp) would
  also be worth adding.
- The partner APIs are simulated, and the LLM path is tested with a mocked HTTP transport rather than a live call.
- No metrics/tracing yet (Prometheus / OpenTelemetry would be natural additions).

## License

MIT – see [LICENSE](LICENSE).
