import argparse
import asyncio
import hmac
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from contextlib import AsyncExitStack
from pathlib import Path

import httpx

near = {"lat": 12.97, "lng": 77.59}


def headers(a):
    return {"Authorization": "Bearer " + a["token"]}


def signed(o, secret="whsec_aiopen_r2_test"):
    t = str(int(time.time()))
    raw = json.dumps(
        {
            "id": uuid.uuid4().hex,
            "type": "payment.succeeded",
            "data": {"order_id": o["id"], "amount": o["total"]},
        }
    ).encode()
    sig = hmac.digest(secret.encode(), t.encode() + b"." + raw, "sha256").hex()
    return {
        "content": raw,
        "headers": {
            "Content-Type": "application/json",
            "X-Signature": f"t={t},v1={sig}",
        },
    }


async def simulate(n):
    start = time.monotonic()
    url = os.getenv("URL", "http://127.0.0.1:8000").rstrip("/") + "/api/"
    async with AsyncExitStack() as stack:
        # Keep idle long polls out of the order/payment connection pool.
        async def pool():
            return await stack.enter_async_context(
                httpx.AsyncClient(
                    base_url=url,
                    timeout=30,
                    trust_env=not url.startswith("http://127.0.0.1:"),
                    limits=httpx.Limits(
                        max_connections=32, max_keepalive_connections=24
                    ),
                )
            )

        c = await pool()
        polls = [await pool() for _ in range(10)]

        async def post(path, **kw):
            return (await c.post(path, **kw)).raise_for_status().json()

        actors = await post(
            "eval/actors",
            json={
                "riders": 100,
                "customers": 1,
                "restaurants": 1,
                "rider_capacity": 2,
                "near": near,
            },
        )
        shop = actors["restaurants"][0]
        customer = actors["customers"][0]
        limit = asyncio.Semaphore(20)

        async def status(i, a, s):
            await post(f"orders/{i}/status", headers=headers(a), json={"status": s})

        ready = set()

        async def place():
            async with limit:
                o = await post(
                    "orders",
                    headers={**headers(customer), "Idempotency-Key": uuid.uuid4().hex},
                    json={"restaurant_id": shop["id"], "total": 500, "dropoff": near},
                )
                await post("payments/webhook", **signed(o))
                for s in ("ACCEPTED", "READY"):
                    await status(o["id"], shop, s)
                ready.add(o["id"])
                return o["id"]

        taken = set()
        done = set()

        async def ping(r, k):
            await asyncio.sleep(k * 0.01)
            while True:
                now = time.monotonic()
                await post(
                    "riders/" + r["id"] + "/location",
                    headers=headers(r),
                    json={
                        "lat": near["lat"] + k * 0.00001,
                        "lng": near["lng"] + 0.00001 * (now - start),
                    },
                )
                await asyncio.sleep(max(0, 5 - (time.monotonic() - now)))

        async def ride(r, k):
            path = "riders/" + r["id"]
            await asyncio.sleep(k * 0.01)
            while True:
                offers = (
                    (
                        await polls[k // 10].get(
                            path + "/offers", params={"wait": 8}, headers=headers(r)
                        )
                    )
                    .raise_for_status()
                    .json()["offers"]
                )
                assert len(offers) <= r["capacity"]
                for offer in offers:
                    o = await post(
                        path + "/offers/" + offer["offer_id"] + "/accept",
                        headers=headers(r),
                    )
                    i = o["id"]
                    assert i not in taken and o["rider_id"] == r["id"]
                    taken.add(i)
                    for s in ("PICKED_UP", "DELIVERED"):
                        await status(i, r, s)
                    done.add(i)
                    if len(done) == n:
                        finished.set()

        def progress():
            return f"{time.monotonic() - start:.1f}s | ready {len(ready)} | accepted {len(taken)} | delivered {len(done)}/{n}"

        async def report():
            while True:
                await asyncio.sleep(10)
                print(progress(), flush=True)

        finished = asyncio.Event()

        async def produce():
            return await asyncio.gather(*(place() for _ in range(n)))

        async def complete():
            results = await produce()
            await finished.wait()
            if set(results) != taken or taken != done or len(done) != n:
                raise AssertionError("Order ID mismatch")

        workload = asyncio.create_task(complete())
        tasks = [workload, asyncio.create_task(report())]
        for k, r in enumerate(actors["riders"]):
            tasks.extend(
                [asyncio.create_task(ping(r, k)), asyncio.create_task(ride(r, k))]
            )
        try:
            ended, _ = await asyncio.wait(
                tasks,
                timeout=max(0, 120 - (time.monotonic() - start)),
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in ended:
                task.result()
            if workload not in ended:
                raise TimeoutError("120-second limit reached. " + progress())
            print(progress(), flush=True)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def local(n):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    os.environ["URL"] = "http://127.0.0.1:" + port
    with subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("run_eval.py"))],
        env={**os.environ, "PORT": port},
    ) as process:
        try:
            with httpx.Client(timeout=1, trust_env=False) as client:
                for _ in range(150):
                    if process.poll() is not None:
                        raise RuntimeError("Local server exited during startup")
                    try:
                        if client.get(os.environ["URL"] + "/health").is_success:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.2)
                else:
                    raise TimeoutError("Server did not become healthy")
            asyncio.run(simulate(n))
        finally:
            process.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("orders", nargs="?", type=int, default=200)
    parser.add_argument(
        "--local", action="store_true", help="Run a fresh isolated evaluation server"
    )
    args = parser.parse_args()
    if args.orders < 1:
        parser.error("orders must be positive")
    if args.local:
        local(args.orders)
    else:
        asyncio.run(simulate(args.orders))
