"""Build a rider-only plan. Never include another customer's stop in tracking."""

from dispatch import distance


def routes(c, rider):
    start = c.execute("select lat,lng from actors where id=?", (rider,)).fetchone()
    pending = [
        dict(row)
        for row in c.execute(
            """
        select o.id,o.restaurant_id,o.status,o.lat,o.lng,a.lat as x,a.lng as y
        from orders o join actors a on a.id=o.restaurant_id
        where rider_id=? and status in ('READY','PICKED_UP')
        order by o.status,o.updated,o.id""",
            (rider,),
        )
    ]
    plans = []
    while pending:
        first = pending.pop(0)
        pair = [first]
        pickup = first["status"] == "READY"
        origin = (first["x"], first["y"]) if pickup else tuple(start)

        def km(a, b):
            return distance(a["lat"], a["lng"], b["lat"], b["lng"])

        compatible = [
            p
            for p in pending
            if p["restaurant_id"] == first["restaurant_id"]
            and p["status"] == first["status"]
            and km(p, first) <= 1
        ]
        if compatible:
            other = min(compatible, key=lambda p: km(first, p))
            pending.remove(other)
            pair.append(other)
        pair.sort(key=lambda p: distance(*origin, p["lat"], p["lng"]))
        stops = []
        if pickup:
            stops.append(
                {
                    "action": "PICKUP",
                    "order_ids": [p["id"] for p in pair],
                    "lat": origin[0],
                    "lng": origin[1],
                }
            )
        for p in pair:
            stops.append(
                {
                    "action": "DROPOFF",
                    "order_ids": [p["id"]],
                    "lat": p["lat"],
                    "lng": p["lng"],
                }
            )
        plans.append({"batched": len(pair) == 2, "stops": stops})
    return plans
