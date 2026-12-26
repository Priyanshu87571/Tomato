import os
import time

import httpx

from intent import predict


def classify(o):
    s = o["status"]
    if s in ("CANCELLED", "DELIVERED"):
        return "CLOSED", "Tracking has ended."
    if not o["paid"]:
        return "PAYMENT_PENDING", "Payment has not been confirmed."
    if s == "PLACED":
        return "RESTAURANT_PENDING", "Waiting for restaurant acceptance."
    if s == "ACCEPTED":
        return "PREPARATION", "The restaurant has not marked the food ready."
    if not o["rider_id"]:
        return "DISPATCH", "Waiting for a rider to accept."
    if not o["rider_location"]["online"]:
        return "STALE_LOCATION", "No recent rider signal."
    if s == "READY":
        return "PICKUP", "Waiting for pickup."
    return "IN_TRANSIT", "The rider has picked up your food."


def choose(question):
    # The model only selects a read-only tool. It cannot supply an order ID or customer-visible facts.
    key = os.getenv("OPENAI_API_KEY")
    if key:
        try:
            tools = [
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": desc,
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
                for name, desc in [
                    ("track_order", "Where is my order?"),
                    ("explain_delay", "Why is it late?"),
                ]
            ]
            res = httpx.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": "Bearer " + key},
                json={
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": question}],
                    "tools": tools,
                    "tool_choice": "required",
                },
                timeout=4,
            )
            name = res.json()["choices"][0]["message"]["tool_calls"][0]["function"][
                "name"
            ]
            if name in ("track_order", "explain_delay"):
                return name
        except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError):
            pass
    return predict(question)


def track_order(lookup):
    return lookup(), None


def explain_delay(lookup):
    order = lookup()
    return order, max(0, int(time.time() - order["updated"]))


def respond(question, lookup, local=False):
    tool = "explain_delay" if local else choose(question)
    o, age = {"track_order": track_order, "explain_delay": explain_delay}[tool](lookup)
    reason, detail = classify(o)
    answer = f"Order {o['id']} is {o['status']}. {detail}"
    p = o["rider_location"]
    if p:
        answer += f" Last rider position {p['lat']}, {p['lng']}."
    if o["eta_seconds"] is not None:
        answer += f" Estimated remaining time {o['eta_seconds']} seconds."
    if age is not None and reason != "CLOSED":
        answer += f" Last order update was {age} seconds ago. The exact cause of any delay is unconfirmed."
    return {
        "order_id": o["id"],
        "answer": answer,
        "tool": tool,
        "status": o["status"],
        "delay_reason": reason,
        "eta_seconds": o["eta_seconds"],
    }
