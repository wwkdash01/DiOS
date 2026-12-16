"""One public MCP client per configured issuer and callback, provisioned offline."""

import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from filelock import FileLock


def validate_url(value):
    url = urlsplit(value)
    if (
        not url.hostname
        or url.username is not None
        or url.password is not None
        or url.fragment
        or url.query
        or (
            url.scheme != "https"
            and not (
                url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost"}
            )
        )
    ):
        raise ValueError("invalid connection endpoint")
    return url


def discover(issuer, http):
    uri = validate_url(issuer)
    path = "/.well-known/oauth-authorization-server" + uri.path.rstrip("/")
    metadata = http.get(uri._replace(path=path).geturl()).raise_for_status().json()
    if (
        metadata.get("issuer") != issuer
        or "S256" not in metadata.get("code_challenge_methods_supported", [])
        or "none" not in metadata.get("token_endpoint_auth_methods_supported", [])
    ):
        raise ValueError("invalid authorization server")
    names = ("authorization", "token", "registration", "revocation", "introspection")
    endpoints = {k: metadata[k + "_endpoint"] for k in names}
    for endpoint in endpoints.values():
        target = validate_url(endpoint)
        if (target.scheme, target.netloc) != (uri.scheme, uri.netloc):
            raise ValueError("endpoint outside trusted issuer")
    return endpoints


def provision(issuer, callback, output):
    validate_url(callback)
    with (
        FileLock(str(output) + ".lock"),
        httpx.Client(timeout=6, trust_env=False) as http,
    ):
        validate_url(issuer)
        if output.exists():
            record = json.loads(output.read_text())
            if (record["issuer"], record["callback"]) != (
                issuer,
                callback,
            ) or not record.get("client_id"):
                raise ValueError("registration changed; review before replacing")
            return record
        pending = output.with_name(output.name + ".pending")
        if pending.exists():
            raise ValueError("registration unconfirmed; reconcile with issuer")
        endpoints = discover(issuer, http)
        body = {
            "client_name": "DiOS Service Gateway",
            "redirect_uris": [callback],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }
        # A lost response may have created a client. Do not repeat the POST.
        pending.touch(mode=0o600, exist_ok=False)
        result = (
            http.post(endpoints["registration"], json=body).raise_for_status().json()
        )
        if (
            not isinstance(result.get("client_id"), str)
            or not result["client_id"].strip()
            or result.get("token_endpoint_auth_method") != "none"
            or result.get("redirect_uris") != [callback]
            or "client_secret" in result
        ):
            raise ValueError("unexpected client registration")
        record = {
            "issuer": issuer,
            "callback": callback,
            "client_id": result["client_id"],
            "endpoints": endpoints,
        }
        with pending.open("w") as stream:
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, output)
        return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issuer")
    parser.add_argument("callback")
    parser.add_argument("output", type=Path)
    provision(**vars(parser.parse_args()))
