# Tomato Live architecture

[API and setup](README.md) · [Dispatch implementation](dispatch.py) · [Tests](test_api.py)

A single FastAPI process serves HTTP and Server-Sent Events (SSE). Its background worker reads a queue in the same SQLite database as the orders. This lets the restaurant commit the READY transition and its dispatch job together without waiting for a rider search.

## Assignment flow

```mermaid
sequenceDiagram
    participant Shop as Restaurant
    participant API as FastAPI
    participant DB as SQLite WAL
    participant Worker as Dispatch worker
    participant Rider
    participant Buyer as Customer
    Shop->>API: Mark paid, accepted order READY
    API->>DB: Commit READY and enqueue job
    API-->>Shop: READY
    Worker->>DB: Claim due work under write lock
    Worker->>DB: Rank eligible riders and reserve one slot
    Rider->>API: Poll for offers
    API->>DB: Read current offers
    API-->>Rider: Offer ID and order ID
    alt Valid acceptance
        Rider->>API: Accept offer
        API->>DB: Check deadline and capacity, assign, clear job
        Rider->>API: Send location every five seconds
        API->>DB: Replace point and spatial entry
        API-->>Buyer: SSE snapshot with location and ETA
    else Deadline expires
        Worker->>DB: Replace expired offer and try next eligible rider
    end
```

## Data model

These are logical relationships. Application transactions enforce ownership and lifecycle rules.

| Table | Identity and relationships | Purpose |
| --- | --- | --- |
| actors | Unique actor ID, internal rowid links to geo | Role, rider capacity, coordinates and last ping |
| geo | R*Tree keyed by actor rowid | Bounding box search over the latest rider positions |
| orders | Order ID, unique customer and idempotency key pair | Restaurant, customer, optional rider, status, total, payment flag, destination and original payload |
| payments | Unique event ID and unique order ID | Deduplicate provider callbacks |
| jobs | One row per waiting order, indexed by due time | Schedule initial dispatch, retries and expiry |
| offers | Offer ID, unique order ID, rider ID and expiry | Reserve capacity until acceptance or expiry |
| attempts | Composite key of order ID and rider ID | Avoid repeating a rider before other eligible candidates |

## Correctness under concurrency

- **Order creation and payment.** Reusing the same customer key returns the order when payloads match. Changed input conflicts. The webhook verifies the timestamp and HMAC over the raw body. Recording the event and marking the order paid share a transaction. Restaurant acceptance still requires a separate request.
- **Capacity.** The worker counts READY and PICKED_UP assignments plus unexpired offers. It excludes riders at capacity and riders silent for 60 seconds. It searches a spatial bounding box, then ranks by Haversine distance within the configured radius.
- **Concurrent acceptance.** A process lock queues writers before SQLite's BEGIN IMMEDIATE. Under that lock, acceptance validates ownership, expiry, freshness and available capacity. A conditional update requires an unassigned READY order. Assignment and removal of the offer, job and attempts commit together. A competing acceptance gets HTTP 409.
- **Timeout and recovery.** The worker polls every 100 ms for up to 32 jobs. A late acceptance fails at the 30-second deadline even before cleanup. With no candidate the worker retries after one second. Persisted jobs resume after restart if the database survives. Long-poll notifications only wake clients, which reread the database.

## Trade-offs and next steps

| Decision | Benefit | Limit and next step |
| --- | --- | --- |
| SQLite WAL with R*Tree | One transaction covers dispatch and assignment. At 100 riders, five-second pings average 20 writes per second. | One writer per database. Use persistent storage for recovery and PostgreSQL/PostGIS with row-level locks for multiple hosts. |
| SSE snapshots every 500 ms | Reconnecting clients get current state immediately. | Intermediate changes can coalesce. Shared event delivery would reduce reads at high subscriber counts. |
| Straight-line ETA and two-stop batching | Predictable estimates without a routing provider. | ETA excludes traffic and the other delivery stop. A road routing service could estimate both legs. |
| Queue-based surge rule | At 20 due jobs, equal-distance ties favor idle riders. | Citywide demand can hide local hotspots. Measure demand by zone before changing distance ranking. |
| Local limits and tool selection | Per-actor throttling and order support work without external infrastructure. | Multiple processes would need shared counters. Delay labels describe observed stages, not proven causes. |

The free Render demo uses temporary storage and can sleep. The local 300-order simulation uses immediate pickup and delivery. It measures API throughput, not real travel or sustained daily capacity.
