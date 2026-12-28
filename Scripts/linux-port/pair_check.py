#!/usr/bin/env python3
"""End-to-end pairing check against a running Linux hub.

Exercises the same HTTP contract the iPhone app uses for pairing and connection
validation (pair/requests -> local approval -> connection -> capabilities ->
context/v1/status -> conversation snapshot), then revokes the test device.
Default is the loopback Access endpoint; pass --base https://hub.example.com
(optionally --cafile for a private CA) to test the HTTPS reverse proxy path.
"""
from __future__ import annotations

import argparse
import json
import secrets
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path


class Hub:
    def __init__(self, data_dir: Path, *, public: str | None = None, cafile: Path | None = None) -> None:
        connection = json.loads((data_dir / "connection.json").read_text(encoding="utf-8"))
        self.key = (data_dir / "api-key").read_text(encoding="utf-8").strip()
        self.port = int(connection["port"])
        self.workspace = connection["workspace_id"]
        self.instance = connection["instance_id"]
        self.control = f"http://127.0.0.1:{self.port + 3}"
        self.public = public or f"http://127.0.0.1:{self.port + 2}"
        handlers: list[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({})]
        if cafile is not None:
            handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=str(cafile))))
        self.opener = urllib.request.build_opener(*handlers)

    def call(self, base: str, path: str, body: dict | None = None, *, method: str | None = None, token: str | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": "Bearer " + (token if token is not None else self.key)}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(base + path, data=data, headers=headers, method=method or ("POST" if data is not None else "GET"))
        with self.opener.open(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path.home() / "workspace/momo-data")
    parser.add_argument("--base", help="Use the configured external HTTPS endpoint (e.g. https://momo.example.com) instead of loopback")
    parser.add_argument("--cafile", type=Path, help="CA bundle for a private/test HTTPS certificate")
    parser.add_argument("--keep", action="store_true", help="Leave the test device approved")
    args = parser.parse_args()
    hub = Hub(args.data_dir, public=args.base, cafile=args.cafile)
    steps: list[str] = []

    invite = hub.call(hub.control, "/pair/invite", {} if args.base else {"loopback": True})["invitation"]
    payload = json.loads(invite["payload"])
    assert payload["version"] == 1 and payload["application"] == "MoMoAgent"
    assert payload["instance_id"] == hub.instance and payload["endpoint"] == hub.public
    if args.base:
        assert "network" not in payload and "relay_code" not in payload
    steps.append("invite payload")

    credential = secrets.token_hex(32)
    name = "linux-spike-check"
    pending = hub.call(hub.public, "/pair/requests", {"invitation_id": payload["invitation_id"], "name": name}, token=credential)
    assert pending["state"] == "pending" and len(pending["code"]) == 6
    device_id = pending["id"]
    hub.call(hub.control, "/pair/decide", {"id": device_id, "allow": True})
    approved = hub.call(hub.public, "/pair/requests/" + device_id, token=credential)
    assert approved["state"] == "approved"
    connection = approved["connection"]
    assert connection["instance_id"] == hub.instance and connection["workspace_id"] == hub.workspace
    assert connection["base_url"] == hub.public and connection["data_url"] == hub.public + "/context"
    if args.base:
        assert "network" not in connection
    steps.append("pairing approved")

    capabilities = hub.call(hub.public, "/v1/capabilities", token=credential)
    assert capabilities["features"]["run_submission"] is True
    assert capabilities["features"]["runs_idempotency"]["durable"] is True
    steps.append("capabilities")

    status = hub.call(hub.public, "/context/v1/status", token=credential)
    assert status["workspace_id"] == hub.workspace and status["source_sync"] is True
    assert status["memory_writer"] == "SuperAgent"
    steps.append("context/v1/status")

    snapshot = hub.call(hub.public, "/momo/v1/conversation/snapshot", token=credential)
    assert "cursor" in snapshot and "runs" in snapshot
    steps.append("conversation snapshot")

    sources = hub.call(hub.public, "/context/v1/sources?limit=1", token=credential)
    assert "items" in sources
    steps.append("context/v1/sources")

    if not args.keep:
        hub.call(hub.public, "/pair/revoke", {}, token=credential)
        steps.append("pair/revoke")
    print("PASS: " + ", ".join(steps))
    print(f"device_id={device_id}" + ("" if args.keep else " (revoked)"))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"FAIL: {type(error).__name__}: {error}", file=sys.stderr)
        raise SystemExit(1)
