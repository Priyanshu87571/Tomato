"""Smoke test against a running evaluation server in an isolated area."""

import json
import os
import time

import httpx

from simulate import headers, signed


def check_stream():
    with httpx.Client(
        base_url=os.getenv("URL", "http://127.0.0.1:8000") + "/api/"
    ) as c:

        def post(path, **kw):
            return c.post(path, **kw).raise_for_status().json()

        a = post(
            "eval/actors",
            json={
                "riders": 1,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 40, "lng": 10},
            },
        )
        r, s, u = (a[k][0] for k in ("riders", "restaurants", "customers"))
        o = post(
            "orders",
            headers={**headers(u), "Idempotency-Key": "stream"},
            json={"restaurant_id": s["id"], "total": 500},
        )
        post("payments/webhook", **signed(o))
        path = "orders/" + o["id"]
        for status in ["ACCEPTED", "READY"]:
            post(path + "/status", headers=headers(s), json={"status": status})
        rider = "riders/" + r["id"]
        for _ in range(50):
            offers = c.get(rider + "/offers", headers=headers(r)).json()["offers"]
            if offers:
                break
            time.sleep(0.1)
        post(rider + "/offers/" + offers[0]["offer_id"] + "/accept", headers=headers(r))
        with c.stream("GET", path + "/track", headers=headers(u)) as res:
            events = (
                json.loads(line[6:])
                for line in res.raise_for_status().iter_lines()
                if line.startswith("data: ")
            )
            first = next(events)
            post(
                rider + "/location", headers=headers(r), json={"lat": 40.01, "lng": 10}
            )
            second = next(events)
            assert second["eta_seconds"] > first["eta_seconds"]
            post(path + "/status", headers=headers(r), json={"status": "PICKED_UP"})
            assert next(events)["status"] == "PICKED_UP"
            post(path + "/status", headers=headers(r), json={"status": "DELIVERED"})
            assert next(events)["eta_seconds"] == 0
            print("SSE location, ETA and status passed")


if __name__ == "__main__":
    check_stream()
