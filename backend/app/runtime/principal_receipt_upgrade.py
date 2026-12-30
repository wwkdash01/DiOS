"""Interpret only verifiable application transitions in the existing JSON ledger."""
from .principal_operator import allow


def transitions(records, registration):
    closed = {}
    for record in records.values():
        allow(record["request"].get("registration") == registration)
        response = record["response"]
        if response.get("state") in ("pending", "delivered"):
            continue
        allow(response.get("state") in ("revoked", "active") and response.get("revision") not in closed)
        closed[response["revision"]] = record["request"]["stamp"]
    allow(sorted(closed) == list(range(2, len(closed) + 2)))
    return closed

def unissued(row, records):
    return (row["revision"] == 1 and not row["enabled"] and not row["retired"]
            and not row["tokens"][0]["enabled"] and not records)
