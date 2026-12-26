from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

import api
import dispatch
from simulate import headers, near, signed


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch, "DB", str(tmp_path / "test.db"))
    monkeypatch.setattr(api, "SECRET", "whsec_aiopen_r2_test")
    monkeypatch.setenv("EVAL_ENABLED", "1")
    dispatch.init()
    with TestClient(api.app) as c:
        a = c.post(
            "/api/eval/actors",
            json={
                "customers": 2,
                "restaurants": 1,
                "riders": 2,
                "near": near,
                "rider_capacity": 1,
            },
        ).json()
        yield c, a["customers"], a["restaurants"][0], a["riders"]


def race(fn, n=8):
    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(lambda _: fn(), range(n)))


def test_orders(client):
    c, users, s, _r = client

    def create():
        return c.post(
            "/api/orders",
            headers={**headers(users[0]), "Idempotency-Key": "same"},
            json={"restaurant_id": s["id"], "items": [{"price": 100, "quantity": 2}]},
        ).json()

    results = race(create)
    assert len({o["id"] for o in results}) == 1
    o = results[0]
    assert o["total"] == 200
    path = "/api/orders/" + o["id"]
    assert c.get(path).status_code == 401
    assert c.get(path, headers=headers(users[1])).status_code == 403

    def status(v):
        return c.post(
            path + "/status", json={"status": v}, headers=headers(s)
        ).status_code

    assert status("ACCEPTED") == 409
    hook = "/api/payments/webhook"
    assert c.post(hook, **signed(o, "wrong")).status_code == 401
    kw = signed(o)
    assert sorted(race(lambda: c.post(hook, **kw).status_code)) == [200] + [409] * 7
    assert status("READY") == 409
    assert status("ACCEPTED") == 200
    assert status("CANCELLED") == 200
    assert status("READY") == 409
    assert (
        c.post(
            "/api/support/ask",
            headers=headers(users[0]),
            json={"order_id": o["id"], "question": "where"},
        ).json()["status"]
        == "CANCELLED"
    )


def test_dispatch(client):
    c, users, s, r = client

    def rider(a):
        return "/api/riders/" + a["id"]

    c.post(
        rider(r[1]) + "/location",
        headers=headers(r[1]),
        json={"lat": 12.98, "lng": 77.59},
    )
    for i in range(3):
        o = c.post(
            "/api/orders",
            headers={**headers(users[0]), "Idempotency-Key": str(i)},
            json={"restaurant_id": s["id"], "total": 100},
        ).json()
        assert c.post("/api/payments/webhook", **signed(o)).is_success
        for v in ("ACCEPTED", "READY"):
            assert c.post(
                "/api/orders/" + o["id"] + "/status",
                headers=headers(s),
                json={"status": v},
            ).is_success
    race(dispatch.tick)

    def offers(a):
        return c.get(rider(a) + "/offers", headers=headers(a)).json()["offers"]

    assert [len(offers(a)) for a in r] == [1, 1]

    def accept(a, f):
        return c.post(
            rider(a) + "/offers/" + f["offer_id"] + "/accept", headers=headers(a)
        ).status_code

    first = offers(r[0])[0]
    assert sorted(race(lambda: accept(r[0], first))) == [200] + [409] * 7
    old = offers(r[1])[0]
    with dispatch.db() as conn:
        conn.execute("update offers set expires=0")
        conn.execute("update actors set seen=0")
        conn.execute("update jobs set due=0")
    assert accept(r[1], old) == 409
    dispatch.tick()
    assert not offers(r[1])


def test_timeout_rotates_to_next_nearest(client):
    c, users, shop, riders = client

    def path(r):
        return "/api/riders/" + r["id"]

    c.post(
        path(riders[1]) + "/location",
        headers=headers(riders[1]),
        json={"lat": 12.98, "lng": 77.59},
    )
    o = c.post(
        "/api/orders",
        headers={**headers(users[0]), "Idempotency-Key": "timeout"},
        json={"restaurant_id": shop["id"], "total": 10},
    ).json()
    c.post("/api/payments/webhook", **signed(o))
    for s in ("ACCEPTED", "READY"):
        c.post(
            "/api/orders/" + o["id"] + "/status",
            headers=headers(shop),
            json={"status": s},
        )
    dispatch.tick()
    with dispatch.db() as conn:
        offer = conn.execute("select * from offers").fetchone()
        assert offer["rider_id"] == riders[0]["id"]
        conn.execute("update offers set expires=0")
        conn.execute("update jobs set due=0")
    dispatch.tick()
    with dispatch.db(False) as conn:
        assert (
            conn.execute("select rider_id from offers").fetchone()[0] == riders[1]["id"]
        )
    assert (
        c.post(
            path(riders[0]) + "/offers/" + offer["offer_id"] + "/accept",
            headers=headers(riders[0]),
        ).status_code
        == 409
    )


def test_location_burst(client):
    c, _, _, _ = client
    riders = c.post(
        "/api/eval/actors",
        json={"customers": 0, "restaurants": 0, "riders": 100, "near": near},
    ).json()["riders"]

    def ping(rider):
        return c.post(
            f"/api/riders/{rider['id']}/location",
            headers=headers(rider),
            json={"lat": 12.99, "lng": 77.55},
        ).status_code

    with ThreadPoolExecutor(40) as pool:
        assert list(pool.map(ping, riders)) == [200] * 100
    with dispatch.db(False) as conn:
        assert (
            conn.execute(
                "select count(*) from geo where minlat<=12.99 and maxlat>=12.99"
            ).fetchone()[0]
            == 100
        )


def test_batch_support_and_roles(client, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    c, users, shop, riders = client
    rider = riders[0]
    with dispatch.db() as conn:
        conn.execute("update actors set capacity=2 where id=?", (rider["id"],))
        conn.execute("update actors set seen=0 where id=?", (riders[1]["id"],))
    ids = []
    for n in range(2):
        o = c.post(
            "/api/orders",
            headers={**headers(users[0]), "Idempotency-Key": str(n)},
            json={
                "restaurant_id": shop["id"],
                "total": 100,
                "delivery_location": {"lat": 12.972 + n * 0.001, "lng": 77.59},
            },
        ).json()
        ids.append(o["id"])
        assert c.post("/api/payments/webhook", **signed(o)).is_success
        for s in ("ACCEPTED", "READY"):
            assert c.post(
                "/api/orders/" + o["id"] + "/status",
                headers=headers(shop),
                json={"status": s},
            ).is_success
    dispatch.tick()
    path = "/api/riders/" + rider["id"]
    offers = c.get(path + "/offers", headers=headers(rider)).json()["offers"]
    assert len(offers) == 2
    for f in offers:
        assert set(f) == {"offer_id", "order_id"}
        assert c.post(
            path + "/offers/" + f["offer_id"] + "/accept", headers=headers(rider)
        ).is_success
    assert c.get(path + "/route", headers=headers(users[0])).status_code == 403
    plans = c.get(path + "/route", headers=headers(rider)).json()["routes"]
    assert len(plans) == 1 and plans[0]["batched"]
    assert plans[0]["stops"][0]["order_ids"] == ids
    for q, tool in [
        ("where is my order?", "track_order"),
        ("why is it late?", "explain_delay"),
    ]:
        data = {"order_id": ids[0], "question": q}
        assert (
            c.post("/api/support/ask", headers=headers(users[1]), json=data).status_code
            == 403
        )
        a = c.post("/api/support/ask", headers=headers(users[0]), json=data).json()
        assert (
            a["status"] == "READY"
            and a["tool"] == tool
            and a["delay_reason"] == "PICKUP"
        )
    assert c.get("/api/admin/delays", headers=headers(users[0])).status_code == 403
    assert (
        len(
            c.get(
                "/api/admin/delays",
                headers=headers({"token": api.token("ops", "admin")}),
            ).json()
        )
        == 2
    )


def test_limits_and_validation(client, monkeypatch):
    # Keep all 31 requests in the same fixed window.
    from types import SimpleNamespace

    monkeypatch.setattr(
        api, "time", SimpleNamespace(monotonic=lambda: 120, time=api.time.time)
    )
    c, users, _, _ = client
    for _ in range(30):
        api.limit(users[0]["id"], "support", 30)
    res = c.post(
        "/api/support/ask",
        headers=headers(users[0]),
        json={"order_id": "x", "question": "where"},
    )
    assert res.status_code == 429 and res.json()["error"]["code"] == 429
    assert c.post("/api/orders", headers=headers(users[0]), json={}).status_code == 422


def test_surge_spreads_tied_pickups(client):
    _c, users, shop, riders = client
    with dispatch.db() as conn:
        conn.execute("update actors set capacity=2 where role='rider'")
        for n in range(21):
            conn.execute(
                """insert into orders values(?,?,?,null,'READY',100,1,12.97,77.59,0,?,'{}')""",
                (str(n), users[0]["id"], shop["id"], str(n)),
            )
            conn.execute("insert into jobs values(?,?)", (str(n), n))
    dispatch.tick()
    with dispatch.db(False) as conn:
        rows = conn.execute(
            "select rider_id from offers order by rowid limit 2"
        ).fetchall()
        assert {row[0] for row in rows} == {r["id"] for r in riders}


def test_long_poll_cleanup(client):
    c, _, _, riders = client
    r = riders[0]
    path = f"/api/riders/{r['id']}/offers"
    assert c.get(path + "?wait=11", headers=headers(r)).status_code == 422
    result = c.get(path + "?wait=1", headers=headers(r))
    assert result.json() == {"offers": []}
    assert not api.app.state.waiters
