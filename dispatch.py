import asyncio
import logging
import math
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext

_connections = threading.local()
_writer = threading.Lock()
DB = os.getenv("DB", "tomato.db")
RADIUS = float(os.getenv("RADIUS_KM", "5"))


def uid():
    return uuid.uuid4().hex


def distance(a, b, c, d):
    h = (
        math.sin(math.radians(a - c) / 2) ** 2
        + math.cos(math.radians(a))
        * math.cos(math.radians(c))
        * math.sin(math.radians(b - d) / 2) ** 2
    )
    return 12742 * math.asin(math.sqrt(min(1, h)))


@contextmanager
def db(write=True):
    if getattr(_connections, "path", None) != DB:
        c = sqlite3.connect(DB, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        if os.getenv("SQLITE_SYNC") == "NORMAL":
            c.execute("PRAGMA synchronous=NORMAL")
        _connections.connection = c
        _connections.path = DB
    c = _connections.connection
    # Queue local writers before SQLite's busy timeout starts. WAL readers stay concurrent.
    with _writer if write else nullcontext():
        try:
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield c
            c.commit()
        finally:
            c.rollback()


def init():
    with db() as c:
        c.commit()
        c.executescript("""
  pragma journal_mode=WAL;
  create table if not exists actors(id text primary key, role text, capacity integer, lat real,lng real,seen real);
  create virtual table if not exists geo using rtree(key,minlat,maxlat,minlng,maxlng);
  create table if not exists orders(id text primary key,customer_id text,restaurant_id text,rider_id text,status text,total integer,paid integer,lat real,lng real,updated real,ikey text,payload text,unique(customer_id,ikey));
  create index if not exists active_ready on orders(status,rider_id);
  create index if not exists load on orders(rider_id,status);
  create table if not exists payments(id text primary key,order_id text unique);
  create table if not exists jobs(order_id text primary key,due real);
  create index if not exists due on jobs(due);
  create table if not exists offers(offer_id text primary key,order_id text unique,rider_id text,expires real);
  create index if not exists pending on offers(rider_id,expires);
  create table if not exists attempts(order_id text,rider_id text,primary key(order_id,rider_id));
  """)


def locate(c, r, p):
    c.execute(
        "update actors set lat=?,lng=?,seen=? where id=?",
        (p.lat, p.lng, time.time(), r),
    )
    c.execute(
        "insert or replace into geo select rowid,lat,lat,lng,lng from actors where id=?",
        (r,),
    )


def clear(c, o):
    for table in ("jobs", "offers", "attempts"):
        c.execute(f"delete from {table} where order_id=?", (o,))


def tick():
    notified = set()
    with db(False) as c:
        if not c.execute(
            "select 1 from jobs where due<=? limit 1", (time.time(),)
        ).fetchone():
            return
    with db() as c:
        now = time.time()
        # When many orders are due, spread equal-distance offers over idle
        # riders first. Outside surge, keep nearby same-shop pickups together.
        surge = (
            c.execute(
                "select 1 from jobs where due<=? limit 1 offset 19", (now,)
            ).fetchone()
            is not None
        )
        for o, x, y in c.execute(
            """select j.order_id,a.lat,a.lng from jobs j join orders o on o.id=j.order_id
    join actors a on a.id=o.restaurant_id where due<=? order by due limit 32""",
            (now,),
        ).fetchall():
            c.execute("delete from offers where order_id=?", (o,))
            dy = RADIUS / 110
            dx = dy / max(0.000001, math.cos(math.radians(min(90, abs(x) + dy))))
            if abs(y) + dx >= 180:
                dx = 360
            rows = c.execute(
                """select a.id,lat,lng,t.rider_id from geo g join actors a on a.rowid=g.key
    left join attempts t on t.order_id=? and t.rider_id=a.id
    where maxlat>=? and minlat<=? and maxlng>=? and minlng<=? and seen>?
    and capacity > (select count(*) from orders where rider_id=a.id and status in ('READY','PICKED_UP'))
    + (select count(*) from offers where rider_id=a.id and expires>?)""",
                (o, x - dy, x + dy, y - dx, y + dx, now - 60, now),
            )
            choices = sorted(
                (distance(x, y, a, b), r, tried) for r, a, b, tried in rows
            )
            choices = [v for v in choices if v[0] <= RADIUS]
            due = now + 1
            if choices:
                fresh = [v for v in choices if not v[2]]
                if not fresh:
                    c.execute("delete from attempts where order_id=?", (o,))
                candidates = fresh or choices
                nearest = candidates[0][0]
                tied = [v[1] for v in candidates if v[0] == nearest]
                r = tied[0]
                if len(tied) > 1:
                    # Only break distance ties. Pending offers also count as work.
                    active = c.execute(
                        """select rider_id,case when status='READY' then restaurant_id end,lat,lng from orders
                          where rider_id is not null and status in ('READY','PICKED_UP')
                          union all select f.rider_id,p.restaurant_id,p.lat,p.lng
                          from offers f join orders p on f.order_id=p.id where f.expires>?""",
                        (now,),
                    ).fetchall()
                    busy = {v[0] for v in active}
                    if surge:
                        r = next((v for v in tied if v not in busy), r)
                    else:
                        shop, lat, lng = c.execute(
                            "select restaurant_id,lat,lng from orders where id=?", (o,)
                        ).fetchone()
                        match = {
                            i
                            for i, s, a, b in active
                            if s == shop and distance(lat, lng, a, b) <= 1
                        }
                        r = next((v for v in tied if v in match), r)
                notified.add(r)
                due = now + 30
                c.execute("insert into offers values(?,?,?,?)", (uid(), o, r, due))
                c.execute("insert into attempts values(?,?)", (o, r))
            c.execute("update jobs set due=? where order_id=?", (due, o))

    return notified


async def worker(waiters):
    while True:
        try:
            assigned = await asyncio.to_thread(tick)
            for rider in assigned or ():
                for event in waiters.get(rider, ()):
                    event.set()
        except Exception:
            logging.getLogger(__name__).exception("Dispatch failed, retrying")
        await asyncio.sleep(0.1)
