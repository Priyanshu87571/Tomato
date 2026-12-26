import asyncio
import hmac
import json
import os
import re
import secrets
import time
from collections import Counter
from contextlib import asynccontextmanager, suppress
from threading import Lock
from typing import Annotated, Literal

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPBearer
from pydantic import AliasChoices, BaseModel, Field
from starlette.exceptions import HTTPException as HTTPError

from dispatch import clear, db, distance, init, locate, uid, worker
from routing import routes
from support import respond

KEY = os.getenv("JWT_SECRET") or secrets.token_hex(32)
SECRET = os.getenv("WEBHOOK_SECRET", "")


@asynccontextmanager
async def lifespan(app):
    init()
    app.state.waiters = {}
    task = asyncio.create_task(worker(app.state.waiters))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Tomato Live", lifespan=lifespan)


@app.exception_handler(HTTPError)
@app.exception_handler(RequestValidationError)
@app.exception_handler(Exception)
async def error(req, e):
    code, msg = 500, "Internal error"
    if isinstance(e, HTTPError):
        code, msg = e.status_code, e.detail
    if isinstance(e, RequestValidationError):
        first = e.errors()[0]
        code, msg = 422, f"{'.'.join(map(str, first['loc']))} {first['msg']}"
    return JSONResponse({"error": {"code": code, "message": msg}}, status_code=code)


def check(ok, code=403, msg="Forbidden"):
    if not ok:
        raise HTTPException(code, msg)


def token(i, role):
    return jwt.encode(
        {"sub": i, "role": role, "exp": int(time.time()) + 86400},
        KEY,
        algorithm="HS256",
    )


bearer = Depends(HTTPBearer(auto_error=False))


async def auth(credentials=bearer):
    check(credentials, 401, "Missing bearer token")
    try:
        return jwt.decode(
            credentials.credentials,
            KEY,
            algorithms=["HS256"],
            options={"require": ["sub", "role", "exp"]},
        )
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Invalid or expired token")


User = Annotated[dict, Depends(auth)]


class Point(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


Count = Annotated[int, Field(ge=0, le=1000)]


class Actors(BaseModel):
    riders: Count
    restaurants: Count
    customers: Count
    near: Point
    rider_capacity: int = Field(default=2, ge=1, le=10)


@app.post("/api/eval/actors")
def actors(body: Actors):
    check(os.getenv("EVAL_ENABLED") == "1", 404, "Disabled")
    result = {}
    with db() as c:
        for role in ["customer", "restaurant", "rider"]:
            key = role + "s"
            result[key] = []
            for _ in range(getattr(body, key)):
                i = uid()
                c.execute(
                    "insert into actors values(?,?,?,?,?,0)",
                    (i, role, body.rider_capacity, body.near.lat, body.near.lng),
                )
                item = {"id": i, "token": token(i, role)}
                if role == "rider":
                    locate(c, i, body.near)
                    item.update(capacity=body.rider_capacity)
                result[key].append(item)
    return result


class Item(BaseModel):
    name: str = Field(default="Meal", max_length=120)
    quantity: int = Field(
        default=1, ge=1, le=1000, validation_alias=AliasChoices("quantity", "qty")
    )
    price: int = Field(
        gt=0, le=10000000, validation_alias=AliasChoices("price", "unit_price")
    )


class Order(BaseModel):
    restaurant_id: str
    items: list[Item] = Field(default_factory=list, max_length=100)
    total: int | None = Field(default=None, gt=0, le=10**12)
    delivery_location: Point | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "delivery_location", "dropoff", "delivery_address"
        ),
    )


def get(c, i):
    row = c.execute("select * from orders where id=?", (i,)).fetchone()
    check(row, 404, "Order not found")
    return dict(row)


def view(o):
    return {k: v for k, v in o.items() if k not in ("ikey", "payload")}


@app.post("/api/orders", status_code=201)
def create(
    body: Order, u: User, idempotency_key: str = Header(min_length=1, max_length=200)
):
    check(u["role"] == "customer")
    total = sum(i.quantity * i.price for i in body.items) or body.total
    check(total and body.total in (None, total), 422, "Supply items or matching total")
    payload = body.model_dump_json()
    with db() as c:
        old = c.execute(
            "select * from orders where customer_id=? and ikey=?",
            (u["sub"], idempotency_key),
        ).fetchone()
        if old:
            check(old["payload"] == payload, 409, "Key reused with different order")
            return view(dict(old))
        a = c.execute(
            "select * from actors where id=? and role='restaurant'",
            (body.restaurant_id,),
        ).fetchone()
        check(a, 404, "Restaurant not found")
        p = body.delivery_location or Point(lat=a["lat"], lng=a["lng"])
        i = uid()
        c.execute(
            "insert into orders values(?,?,?,null,'PLACED',?,0,?,?,?,?,?)",
            (
                i,
                u["sub"],
                body.restaurant_id,
                total,
                p.lat,
                p.lng,
                time.time(),
                idempotency_key,
                payload,
            ),
        )
        return view(get(c, i))


class Data(BaseModel):
    order_id: str
    amount: int = Field(strict=True, gt=0)


class Payment(BaseModel):
    id: str = Field(min_length=1, max_length=150)
    type: Literal["payment.succeeded"]
    data: Data


@app.post("/api/payments/webhook")
async def webhook(
    body: Payment, request: Request, x_signature: str = Header(default="")
):
    raw = await request.body()
    m = re.fullmatch(r"t=(\d{1,12}),v1=([a-f0-9]{64})", x_signature)
    check(SECRET, 503, "Webhook disabled")
    check(
        m
        and abs(time.time() - int(m[1])) <= 300
        and hmac.compare_digest(
            m[2],
            hmac.digest(SECRET.encode(), m[1].encode() + b"." + raw, "sha256").hex(),
        ),
        401,
        "Invalid signature or timestamp",
    )
    return await asyncio.to_thread(pay, body)


def pay(body):
    with db() as c:
        o = get(c, body.data.order_id)
        check(o["total"] == body.data.amount, 422, "Amount mismatch")
        check(
            o["status"] == "PLACED"
            and not o["paid"]
            and not c.execute(
                "select 1 from payments where id=?", (body.id,)
            ).fetchone(),
            409,
            "Replay or closed order",
        )
        c.execute("insert into payments values(?,?)", (body.id, o["id"]))
        c.execute("update orders set paid=1 where id=?", (o["id"],))
        return {"paid": True}


class Change(BaseModel):
    status: Literal["ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


@app.post("/api/orders/{id}/status")
def change(id: str, body: Change, u: User):
    with db() as c:
        o = get(c, id)
        s = body.status
        prev = o["status"]
        if s == "CANCELLED":
            check(
                u["role"] == "admin"
                or u["sub"] == o["restaurant_id"]
                or (u["sub"] == o["customer_id"] and prev == "PLACED")
            )
            check(prev in ("PLACED", "ACCEPTED", "READY"), 409, "Cannot cancel")
            clear(c, id)
        else:
            check(
                u["role"] == "admin"
                or u["sub"]
                == o["restaurant_id" if s in ("ACCEPTED", "READY") else "rider_id"]
            )
            check(
                o["paid"]
                and {
                    "PLACED": "ACCEPTED",
                    "ACCEPTED": "READY",
                    "READY": "PICKED_UP",
                    "PICKED_UP": "DELIVERED",
                }.get(prev)
                == s
                and (s != "PICKED_UP" or o["rider_id"]),
                409,
                "Illegal transition or unpaid",
            )
            if s == "READY":
                c.execute("insert into jobs values(?,?)", (id, time.time()))
        c.execute(
            "update orders set status=?,updated=? where id=?", (s, time.time(), id)
        )
        return view(get(c, id))


def own(id, u):
    check(u["role"] == "rider" and id == u["sub"])


@app.post("/api/riders/{id}/location")
def location(id: str, p: Point, u: User):
    limit(u["sub"], "location", 120)
    own(id, u)
    with db() as c:
        locate(c, id, p)
    return {"ok": True}


@app.get("/api/riders/{id}/offers")
async def offers(id: str, u: User, request: Request, wait: int = 0):
    """Optional long polling in seconds. Default requests still return immediately."""
    own(id, u)
    check(0 <= wait <= 10, 422, "wait must be between 0 and 10 seconds")
    if not wait:
        return await asyncio.to_thread(read_offers, id)
    waiters = request.app.state.waiters
    event = asyncio.Event()
    # Register before reading so an offer committed during the read is never missed.
    group = waiters.setdefault(id, set())
    group.add(event)
    try:
        current = await asyncio.to_thread(read_offers, id)
        if current["offers"]:
            return current
        with suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), wait)
        return await asyncio.to_thread(read_offers, id)
    finally:
        group.discard(event)
        if not group:
            del waiters[id]


def read_offers(id):
    with db(False) as c:
        return {
            "offers": [
                dict(r)
                for r in c.execute(
                    "select offer_id,order_id from offers where rider_id=? and expires>?",
                    (id, time.time()),
                )
            ]
        }


@app.post("/api/riders/{id}/offers/{offerId}/accept")
def accept(id: str, offerId: str, u: User):
    own(id, u)
    with db() as c:
        now = time.time()
        row = c.execute(
            "select order_id from offers where rider_id=? and offer_id=? and expires>?",
            (id, offerId, now),
        ).fetchone()
        check(row, 409, "Offer expired or unavailable")
        i = row[0]
        changed = c.execute(
            """update orders set rider_id=?,updated=? where id=? and status='READY' and rider_id is null
   and (select count(*) from orders where rider_id=? and status in ('READY','PICKED_UP'))
   < (select capacity from actors where id=? and seen>?)""",
            (id, now, i, id, id, now - 60),
        )
        check(changed.rowcount, 409, "Rider or order unavailable")
        clear(c, i)
        return view(get(c, i))


def snapshot(id, u):
    with db(False) as c:
        o = view(get(c, id))
        check(
            u["role"] == "admin"
            or u["sub"] in (o["customer_id"], o["restaurant_id"], o["rider_id"])
        )
        o.update(rider_location=None, eta_seconds=None)
        if o["status"] == "DELIVERED":
            o.update(eta_seconds=0)
        if o["rider_id"] and o["status"] in ("READY", "PICKED_UP"):
            x, y, seen = c.execute(
                "select lat,lng,seen from actors where id=?", (o["rider_id"],)
            ).fetchone()
            o["rider_location"] = {
                "lat": x,
                "lng": y,
                "seen": seen,
                "online": seen > time.time() - 60,
            }
            if o["rider_location"]["online"]:
                eta = 0
                if o["status"] == "READY":
                    a, b = c.execute(
                        "select lat,lng from actors where id=?", (o["restaurant_id"],)
                    ).fetchone()
                    eta = 120 + distance(x, y, a, b) * 180
                    x, y = a, b
                o["eta_seconds"] = round(eta + distance(x, y, o["lat"], o["lng"]) * 180)
        return o


@app.get("/api/orders/{id}")
def order(id: str, u: User):
    return snapshot(id, u)


@app.get(
    "/api/orders/{id}/track",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def track(id: str, u: User):
    initial = await asyncio.to_thread(snapshot, id, u)

    async def events():
        current = initial
        last = None
        idle = 0
        while time.time() < u["exp"]:
            if current != last:
                yield "data: " + json.dumps(current) + "\n\n"
                last = current
                idle = 0
            elif idle >= 30:
                yield ": heartbeat\n\n"
                idle = 0
            if current["status"] in ("CANCELLED", "DELIVERED"):
                return
            await asyncio.sleep(0.5)
            idle += 1
            current = await asyncio.to_thread(snapshot, id, u)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class Question(BaseModel):
    order_id: str
    question: str = Field(
        min_length=1,
        max_length=500,
        validation_alias=AliasChoices("question", "message"),
    )


@app.post("/api/support/ask")
def ask(body: Question, u: User):
    limit(u["sub"], "support", 30)
    check(u["role"] in ("customer", "admin"))
    # Check access before any external model call.
    snapshot(body.order_id, u)
    return respond(body.question, lambda: snapshot(body.order_id, u))


@app.get("/api/admin/delays")
def delays(u: User):
    check(u["role"] == "admin")
    with db(False) as c:
        ids = c.execute(
            "select id from orders where status not in ('DELIVERED','CANCELLED') order by updated limit 100"
        ).fetchall()
    return [respond("why late", lambda i=i: snapshot(i, u), local=True) for (i,) in ids]


@app.get("/health")
def health():
    return {"ok": True}


# Per-process fixed windows bound expensive support calls and location bursts.

counts = Counter()
window = 0
mutex = Lock()


def limit(actor, kind, maximum):
    global window
    with mutex:
        minute = int(time.monotonic() / 60)
        if minute != window:
            counts.clear()
            window = minute
        counts[actor, kind] += 1
        check(counts[actor, kind] <= maximum, 429, "Per-minute limit exceeded")


@app.get("/api/riders/{id}/route")
def route(id: str, u: User):
    own(id, u)
    with db(False) as c:
        return {"routes": routes(c, id)}


@app.get("/", include_in_schema=False)
def home():
    return {"service": "Tomato Live", "docs": "/docs", "health": "/health"}
