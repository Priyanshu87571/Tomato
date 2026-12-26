# Tomato Live

[Live API](https://tomato-live-zi0r.onrender.com) · [Swagger UI](https://tomato-live-zi0r.onrender.com/docs) · [OpenAPI schema](https://tomato-live-zi0r.onrender.com/openapi.json) · [Health check](https://tomato-live-zi0r.onrender.com/health) · [Deployment guide](DEPLOY.md)

Tomato Live dispatches food orders to nearby riders and streams delivery progress to customers. When a restaurant marks an order ready, a background worker offers it to the nearest eligible rider. The rider has **30 seconds** to accept. Customers can follow the assigned rider’s location, order status and estimated arrival time over Server-Sent Events (SSE).

> [!IMPORTANT]
> The public demo accepts synthetic users and mock payments. Use test data only. Render’s free instance may take 50 seconds or more to wake up. Its local database can be lost on restart or redeployment.

## Quick start

Use Python 3.12 or 3.13 with SQLite R*Tree support. Run the commands from the repository root.

~~~sh
git clone https://github.com/Priyanshu87571/Tomato.git
cd Tomato
~~~

**Windows PowerShell**

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_eval.py
~~~

**Linux or macOS**

~~~sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python run_eval.py
~~~

Open [local Swagger UI](http://127.0.0.1:8000/docs). The [health endpoint](http://127.0.0.1:8000/health) should return `{"ok":true}`. The evaluation launcher binds to loopback and creates a fresh database each time. On Windows, it stores test runs under `%LOCALAPPDATA%\TomatoLive`.

### Verify a complete delivery

Keep the server running. In a second terminal, run [check_stream.py](check_stream.py) from the project directory. The script creates test actors, submits a signed payment, accepts a rider offer and checks that movement, pickup and delivery update the same SSE stream.

~~~powershell
# Windows PowerShell
.\.venv\Scripts\python.exe check_stream.py
~~~

~~~sh
# Linux or macOS
.venv/bin/python check_stream.py
~~~

Expected output is `SSE location, ETA and status passed`. Set the `URL` environment variable to a server origin without a trailing slash to check another deployment.

## Architecture

The FastAPI application, dispatch worker and SSE endpoint run in one process. SQLite stores orders, jobs, offers and the latest rider positions. Write-ahead logging (WAL) lets readers continue while a writer commits.

~~~mermaid
flowchart LR
    C[Customer] -->|Place order| A[FastAPI]
    P[Mock provider] -->|Signed payment| A
    R[Restaurant] -->|Mark ready| A
    D[Rider] -->|Location and acceptance| A
    A -->|Transactional writes| S[(SQLite WAL + R*Tree)]
    S -->|Due jobs| W[Dispatch worker]
    W -->|Reserve offer| S
    S -->|Current offers| A
    A -->|Offer polling| D
    S -->|Order snapshots| T[SSE tracking]
    T -->|Status, location and ETA| C
~~~

| Module | Responsibility |
| --- | --- |
| [api.py](api.py) | Authentication, validation, orders, payments, offer acceptance and SSE |
| [dispatch.py](dispatch.py) | Database schema, spatial search, queue processing and offer expiry |
| [routing.py](routing.py) | Shared pickups and drop-off sequencing |
| [support.py](support.py) and [intent.py](intent.py) | Tool selection, authorized order lookup and delay classification |

## Order lifecycle

~~~text
PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED
~~~

| Action | Who performs it | Effect |
| --- | --- | --- |
| Place an order | Customer | Creates a `PLACED` order with a customer-scoped idempotency key |
| Confirm payment | Mock provider | Records payment while the order remains `PLACED` |
| Accept and prepare | Restaurant | Moves a paid order to `ACCEPTED`, then to `READY` |
| Accept an offer | Rider | Assigns the rider while the order remains `READY` |
| Pick up and deliver | Assigned rider | Moves the order to `PICKED_UP`, then `DELIVERED` |

Customers can cancel their own `PLACED` orders. Restaurants and admins can cancel before pickup. Cancellation stops dispatch and removes pending offers. Admins can apply legal transitions. The mock payment flow does not issue refunds.

## API reference

Send JSON request bodies and use `Authorization: Bearer <token>` for protected routes. Tokens expire after 24 hours. In Swagger UI, select **Authorize** and paste the token value. Access is scoped to the authenticated actor and their relationship to the order.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Check service availability |
| POST | `/api/eval/actors` | Create test actors and JWTs when evaluation is enabled |
| POST | `/api/orders` | Create an order with an `Idempotency-Key` header |
| POST | `/api/payments/webhook` | Confirm a mock payment using `X-Signature` |
| POST | `/api/orders/{id}/status` | Apply a legal transition or cancellation |
| GET | `/api/orders/{id}` | Read the current order, including `id`, `status` and `total` |
| GET | `/api/orders/{id}/track` | Subscribe to SSE snapshots |
| POST | `/api/riders/{id}/location` | Update the rider’s coordinates |
| GET | `/api/riders/{id}/offers` | List pending offers, optionally using `?wait=8` |
| POST | `/api/riders/{id}/offers/{offerId}/accept` | Claim a valid offer with an empty request body |
| GET | `/api/riders/{id}/route` | Read the rider’s suggested pickup and delivery stops |
| POST | `/api/support/ask` | Ask about order progress or a delay |
| GET | `/api/admin/delays` | Review up to 100 active orders, oldest update first |

Errors follow a common format, for example `{"error":{"code":409,"message":"Offer expired or unavailable"}}`.

### Test actors and order creation

Send this body to `POST /api/eval/actors`.

~~~json
{
  "riders": 1,
  "restaurants": 1,
  "customers": 1,
  "near": {"lat": 12.97, "lng": 77.59},
  "rider_capacity": 2
}
~~~

Each actor has an `id` and `token`. Riders also have a `capacity`. Use the customer token and a unique `Idempotency-Key` to call `POST /api/orders`. Replace the restaurant ID with the one returned above.

~~~json
{
  "restaurant_id": "<restaurant-id>",
  "items": [{"name": "Pasta", "price": 500, "quantity": 2}],
  "delivery_location": {"lat": 12.98, "lng": 77.58}
}
~~~

The total is 1,000 minor currency units. The mock accepts client-supplied prices or a positive `total` in place of items. An omitted destination defaults to the pickup point. Repeating the same customer, key and payload returns the current order. Reusing the key with a different payload returns HTTP 409.

### Payment verification

The webhook accepts `payment.succeeded` events. The amount must match the order total. Sign the exact bytes sent over HTTP, including any whitespace. [simulate.py](simulate.py) provides a reusable signing helper.

~~~python
import httpx
from simulate import signed

# Use the order JSON returned by POST /api/orders.
def confirm_payment(order):
    response = httpx.post(
        "http://127.0.0.1:8000/api/payments/webhook",
        **signed(order),
    )
    response.raise_for_status()
    return response.json()
~~~

The header is `X-Signature: t=<unix-seconds>,v1=<hex-digest>`. The digest is HMAC-SHA256 over the timestamp, a period and the raw body, using the webhook secret. The server allows five minutes of clock skew. Duplicate events and repeat payments return HTTP 409 without applying payment twice.

### Live tracking

Set `TOKEN` to the customer JWT and `ID` to the order ID. Run this command in a POSIX shell.

~~~sh
curl -N -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8000/api/orders/$ID/track"
~~~

The stream sends an initial JSON snapshot and samples for changes every 500 ms. It sends an idle heartbeat about every 15 seconds and closes on delivery, cancellation or token expiry. Rapid changes can appear together in one snapshot. Reconnecting returns the latest state.

The ETA assumes straight-line travel at 20 km/h. Before pickup it includes the trip to the restaurant and two minutes for handoff. An unassigned or offline rider has an unknown ETA. Delivery sets the ETA to zero.

### Order support

~~~json
{"order_id": "<order-id>", "question": "Why is it late?"}
~~~

The support endpoint checks access before selecting `track_order` or `explain_delay`. With `OPENAI_API_KEY` configured, GPT-4o-mini selects the tool. Otherwise a local multinomial naive Bayes classifier handles the question. The server supplies the authorized order ID and renders the answer from a fresh database snapshot.

Operations staff can distinguish pending payment, preparation, dispatch, pickup, stale location and transit. These categories describe the observed stage. The system cannot infer an unreported cause such as traffic.

## Dispatch guarantees

**How does the nearest rider receive an offer?** The restaurant’s `READY` update and queue insertion commit together. A worker checks every 100 ms for up to 32 due jobs. An R*Tree query narrows the search, then Haversine distance ranks eligible riders within 5 km by default. If no rider has capacity, the worker retries after one second.

**What prevents double assignment?** SQLite’s `BEGIN IMMEDIATE` serializes writes. Each order has at most one pending offer. Live offers reserve capacity alongside active deliveries. Acceptance checks the rider, deadline, freshness and available capacity, then conditionally updates an unassigned `READY` order. Assignment and queue cleanup commit together. A competing request cannot claim the same order.

**What happens after 30 seconds?** Acceptance checks expiry after acquiring the write lock. A late attempt returns HTTP 409 even if the worker has not yet replaced the offer. The worker tries the next eligible rider before starting a new cycle. Riders can request immediate results or long-poll for up to 10 seconds.

**How do location writes scale?** At five-second intervals, 100 riders generate about 20 updates per second. Each ping replaces one position and its spatial index entry. Storage grows with rider count. Riders silent for 60 seconds become ineligible without needing an index cleanup job.

## Batching, demand and limits

- **Batching.** Two compatible orders assigned to one rider can share a restaurant pickup when their destinations are within 1 km. The suggested route visits the nearer destination first. Per-order ETAs exclude the extra stop.
- **Demand.** At equal pickup distance, dispatch normally favors a compatible batch. When at least 20 jobs are due, it favors an idle rider among tied candidates.
- **Rate limits.** Each actor gets 120 location updates and 30 support requests per minute, counted separately per process. Excess requests return HTTP 429.

## Tests and performance

Run these commands in an activated virtual environment. On Windows, replace `python` with `.\.venv\Scripts\python.exe` to skip activation.

~~~sh
python -m pytest -q
python simulate.py --local
python simulate.py 300 --local
~~~

The [integration suite](test_api.py) covers order transitions, payment replay, competing accepts, expired offers, location bursts, batching, support permissions, surge behavior, rate limits and long-poll cleanup.

| Observed Windows run | Result |
| --- | --- |
| Automated tests | 8 passed |
| Moving riders | 100 |
| Orders delivered | 300 of 300 |
| Elapsed time | 21.3 seconds against a 120-second limit |

The simulator defaults to 200 orders and uses 20 concurrent producers. Each `--local` run starts a separate loopback server with a fresh database, checks readiness and shuts down after the test. Rider pings run independently of offer polling. The client checks for duplicate assignments and matches completed IDs against created orders.

The benchmark simulates immediate pickup and delivery. It measures local API throughput with SQLite WAL `synchronous=NORMAL`. It does not establish hosted performance or sustained capacity for 50,000 daily orders.

## Deployment and configuration

See [DEPLOY.md](DEPLOY.md) for Windows and Render instructions. The [Render Blueprint](render.yaml) runs one Uvicorn worker. For Docker with a persistent local volume, use the following commands in a POSIX shell.

~~~sh
export JWT_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
docker build -t tomato-live .
docker run --rm -p 127.0.0.1:8000:8000 -v tomato-data:/data -e JWT_SECRET tomato-live
~~~

| Variable | Purpose |
| --- | --- |
| `JWT_SECRET` | Signing key. Keep it stable across restarts to preserve token validity. |
| `EVAL_ENABLED` | Set to `1` to expose test actor creation. |
| `WEBHOOK_SECRET` | The assignment’s mock provider uses `whsec_aiopen_r2_test`. |
| `DB` | SQLite path. Docker uses `/data/tomato.db`. The free Render demo uses `/tmp/tomato.db`. |
| `RADIUS_KM` | Maximum rider search radius. Defaults to `5`. |
| `PORT` | HTTP port. Local launchers default to `8000`. |
| `OPENAI_API_KEY` | Optional external support tool selection. |

For local admin testing, run the following in a POSIX shell with the same exported `JWT_SECRET` as the server.

~~~sh
python -c 'from api import token; print(token("ops", "admin"))'
~~~

The evaluation launchers enable public fixture creation and the known test secret. For private use, start Uvicorn directly with independent secrets, disable evaluation access and provision actors separately. Keep credentials out of Git.

**Storage and scale.** Queued jobs survive restarts only when the database file persists. SQLite has one writer, and long-poll notifications and rate limits are process-local. A multi-host deployment would need shared transactional storage, shared rate limits and cross-process event delivery.

## Evaluation guide

[Architecture, data model and trade-offs](ARCHITECTURE.md) · [Environment example](.env.example)

### Test logins

The demo issues short-lived test identities on demand. No shared passwords are required. In Swagger UI, execute `POST /api/eval/actors` with the sample body above. Copy an actor's token into **Authorize**. Switch tokens when changing roles.

| Role | Credential source | Test action |
| --- | --- | --- |
| Customer | customers[0].token | Create and track an order or ask about a delay |
| Restaurant | restaurants[0].token | Accept a paid order and mark it ready |
| Rider | riders[0].token | Update position, accept offers and deliver |
| Admin | Local operator token command above | Inspect delay classifications |

The fixture endpoint does not issue admin credentials. Tokens expire after 24 hours. The local evaluation launcher configures mock payments automatically. For a direct Uvicorn launch, export variables from the example through your shell or hosting dashboard. The application does not load a .env file automatically. The published webhook value is a public test fixture. Keep real signing keys private.

### Feature status

| Area | Status and scope |
| --- | --- |
| M1–M2 | Implemented JWT roles, validation, order transitions, cancellation and idempotency |
| M3–M4 | Implemented location indexing, offline detection, queued dispatch, expiry and capacity checks |
| M5–M6 | Implemented SSE tracking, estimated arrival and signed mock payments |
| M7 | Implemented authorized support tools and delay classification. Local classifier tested. External model integration optional and unverified. |
| G1–G2 | Eight automated tests and a 100-rider simulator with 200 orders by default |
| Bonus | Advisory two-order routes, demand-based distance tie-breaking and process-local rate limits |

### AI usage log

| Stage | Assistance and verification |
| --- | --- |
| Design and implementation | ChatGPT/Codex generated the initial backend and substantial implementation code, including dispatch transactions, API handlers, tracking, support tools and routing. |
| Testing and debugging | Codex generated the integration tests and load simulator and revised them after Windows setup issues, an HTTP 500 and a simulation timeout. The submitter ran the Windows tests and confirmed the 300-order result above. |
| Deployment and documentation | Codex drafted the Docker, CI and Render configuration and documentation. The submitter published the repository and deployed it on Render. A live test checked location, ETA and status events. |
| Runtime AI | The optional model chooses a read-only tool. The offline classifier provides a fallback. Authorized database records supply the facts shown to customers. |
