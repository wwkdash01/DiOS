"""Interpret only verifiable application transitions in the existing JSON ledger."""
from .principal_operator import allow


def transitions(records, registration):
    closed = {}
    for record in records.values():
        allow(record["request"].get("registration") == registration)
        response = record["response"]
        allow(response.get("state") == "revoked" and response.get("revision") not in closed)
        closed[response["revision"]] = record["request"]["stamp"]
    allow(sorted(closed) == list(range(2, len(closed) + 2)))
    return closed
