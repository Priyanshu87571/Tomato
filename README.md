# Tomato Live

**[Windows, GitHub publication and Render deployment](DEPLOY.md)** · [Render configuration](render.yaml) · [Integration tests](test_api.py)

FastAPI, SQLite WAL with R*Tree, durable dispatch queue and SSE. One city, one host. Python 3.12 with SQLite R*Tree enabled.

## Run the evaluation server on Linux or macOS

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export JWT_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
sh run.sh
```

Alternatively run `docker build -t tomato-live .` and `docker run --rm -p 8000:8000 -v tomato-data:/data -e JWT_SECRET tomato-live`. Open http://localhost:8000/docs for Swagger, /openapi.json for schemas and /health for liveness. PORT defaults to 8000. DB defaults to tomato.db outside Docker. Use local persistent storage.

**Evaluation only.** run.sh enables EVAL_ENABLED=1 and sets WEBHOOK_SECRET=whsec_aiopen_r2_test. Anyone can create test users and simulate payments. Never use those settings for real payments. For private operation start `python -m uvicorn api:app` directly with independent secret environment variables and provision users separately. Keep JWT_SECRET stable across restarts or existing tokens expire on restart. Tokens last 24 hours. With the same exported JWT_SECRET as the server, mint an operator token locally using `python -c 'from api import token; print(token("ops","admin"))'`.

## Try a complete order

Use JSON under /api. Send Authorization bearer tokens from the fixture endpoint. Errors use `{"error":{"code":409,"message":"..."}}`. See simulate.py for an executable client including exact signing.

1. POST /eval/actors with `{"riders":1,"restaurants":1,"customers":1,"near":{"lat":12.97,"lng":77.59},"rider_capacity":2}`. Actors start at near. Send rider POST /riders/{id}/location with lat and lng every five seconds.
2. As customer POST /orders with a unique Idempotency-Key and `{"restaurant_id":"...","items":[{"name":"Pasta","price":500,"quantity":2}],"delivery_location":{"lat":12.98,"lng":77.58}}`. Prices and webhook amount are integer minor units. A positive total can replace items. The mock trusts supplied prices. Missing destination defaults to pickup. Same customer and key return the current order, changed input gives 409.
3. POST /payments/webhook with `{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"...","amount":1000}}`. Send X-Signature with t=UNIX,v1=HEX using HMAC-SHA256 over timestamp, a dot and exact request bytes. Five-minute tolerance. Replays return 409 without changing state. Payment leaves the order PLACED.
4. Restaurant POST /orders/{id}/status with `{"status":"ACCEPTED"}` then READY. Customer may cancel PLACED. Restaurant or admin may cancel until pickup using CANCELLED. Refunds are outside this mock.
5. Rider GET /riders/{id}/offers, POST /riders/{id}/offers/{offerId}/accept with no body, then post PICKED_UP and DELIVERED to the status endpoint. Admin may apply legal transitions.
6. Customer GET /orders/{id} or stream snapshots with `curl -N -H "Authorization: Bearer $TOKEN" "http://localhost:8000/api/orders/$ID/track"`. Each SSE data line is JSON. Latest state sampled every 500 ms, heartbeat every 15 seconds, terminal state ends stream. Fast changes can coalesce. Reconnect for current state. ETA assumes 20 km/h straight-line travel via pickup plus two minutes for handoff. Offline or unassigned means unknown ETA.
7. POST /support/ask with `{"order_id":"...","question":"Why is it late?"}`. With OPENAI_API_KEY the question goes to GPT-4o-mini for tool selection. Without a key or if the provider fails, a small offline multinomial naive Bayes classifier selects track_order or explain_delay. The training phrases are in intent.py. No model writes user-facing facts. The server binds the order ID and permissions, reads a snapshot and renders facts. GET /admin/delays lists up to 100 oldest active updates with stage classifications. These indicate possible bottlenecks, not verified causes. Per-process limits allow 30 support requests and 120 location writes per actor per minute.

## Concurrency and scaling

READY and the queue insert commit together. dispatch.py polls every 100 ms and processes up to 32 due jobs per transaction. R*Tree narrows the search, then Haversine distance ranks riders within RADIUS_KM (default 5). Pings replace one position and spatial entry. After 60 seconds of silence riders are excluded even if the index still contains them.

BEGIN IMMEDIATE serializes writers. One offer per order reserves capacity alongside active deliveries. Acceptance checks ownership, expiry, online state, remaining capacity and an empty rider field under the write lock. Assignment and queue cleanup commit together. After 30 seconds the old ID fails even before the worker runs. The worker tries unvisited eligible riders before restarting the cycle. No capacity triggers a one-second retry. Jobs survive restart.

SQLite has one writer. For multiple hosts move dispatch to transactional row locks in PostgreSQL/PostGIS and fan out changes through pub/sub to avoid per-subscriber polling. ## Batching, surge and limits

GET /api/riders/{id}/route returns pickup and drop-off stops for the authenticated rider. Ready orders from the same restaurant with destinations within 1 km are paired for one pickup and nearer drop-off first. After pickup the plan is recomputed from the current rider position. The plan is advisory. ETA is per order and excludes the extra stop.

At equal pickup distance dispatch normally favors a compatible same-restaurant batch. With at least 20 due jobs it instead prioritizes an idle rider to spread pickup work. The distance, freshness, timeout and capacity checks still apply. This threshold measures citywide queue pressure. Location and support limits return HTTP 429 when exceeded.

## Walkthrough

- **Two accept requests** — a write transaction verifies the offer, atomically changes the unassigned READY row and deletes the offer. A competing request sees no valid offer. A failed transaction rolls back all three operations.
- **Late rider** — the timestamp check runs after acquiring the write lock. At or after the deadline the endpoint returns 409 even if the background worker has not rotated the offer yet.
- **Location volume** — 100 riders at five-second intervals average 20 pings per second. Each update replaces the last point in a single transaction. Space grows with riders rather than ping history. The local writer lock limits simultaneous write contention. The load test does not establish sustained 50,000-order daily capacity.

## Verification

```sh
python -m pytest -q
python check_stream.py
python simulate.py
python simulate.py 300
```

The first command uses isolated temporary databases. Run each HTTP script against a fresh evaluation database to avoid unrelated online riders receiving offers. Set URL to change the server origin. The simulator uses 100 riders, five-second pings, 20 concurrent order producers and immediate pickup/delivery. It checks unique assignments and completion within 120 seconds. It defaults to 200 orders. This measures API throughput without real travel times.

For Docker behind a private TLS proxy, BuildKit can mount the host trust bundle without copying it into the image. On this Cloud host use `docker build --secret id=ca,src=/etc/ssl/certs/ca-certificates.crt -t tomato-live .`.

## Windows PowerShell evaluation

From the extracted project directory with the dependencies installed, stop the old server with Ctrl+C. Run `python run_eval.py` using the activated virtual environment. In another activated terminal in the same directory run `python simulate.py 300`. The launcher binds only to loopback, enables test actors and the mock webhook, and uses a new SQLite database under %LOCALAPPDATA%\TomatoLive on each start. Previous runs are retained. Restart before each independent simulation. If an HTTP 500 occurs, inspect the server terminal for the exception.

### One-command load test

Run `python simulate.py 300 --local` with the project dependencies installed. On Windows you can run `.\.venv\Scripts\python.exe simulate.py 300 --local` without activation. This launches a separate loopback server on an available port, waits for health, tests all HTTP endpoints used by the simulator against a new database and stops that server afterward. Existing servers and databases are left alone. Every ten seconds the simulator reports cumulative READY, accepted offer and delivered counts. The 120-second budget includes actor creation and all orders after server startup.

The simulator keeps rider pings independent of offer polling. GET /api/riders/{id}/offers still returns immediately by default. Optional ?wait=8 waits up to eight seconds for the worker to commit a new offer, then reads current database state. Notifications are process-local. The test launcher uses SQLite WAL synchronous=NORMAL to reduce disk flushes for disposable test data. The deployed server keeps default SQLite durability. A local test does not measure remote network or host limits.
