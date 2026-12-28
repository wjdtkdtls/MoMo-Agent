#!/usr/bin/env python3
"""Create a MoMo pairing invitation through the local Access control API.

Prints the QR payload JSON used by the iPhone app. With --qr it also renders a PNG
(requires qrencode). With --wait it waits for a pending phone request and offers to
approve its 6-digit code, which is the step the Mac desktop UI normally performs.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


class Api:
    def __init__(self, data_dir: Path) -> None:
        connection = json.loads((data_dir / "connection.json").read_text(encoding="utf-8"))
        self.key = (data_dir / "api-key").read_text(encoding="utf-8").strip()
        self.port = int(connection["port"])
        self.control = f"http://127.0.0.1:{self.port + 3}"
        self.public = f"http://127.0.0.1:{self.port + 2}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, base: str, path: str, body: dict | None = None, *, method: str | None = None, token: str | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": "Bearer " + (token if token is not None else self.key)}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(base + path, data=data, headers=headers, method=method or ("POST" if data is not None else "GET"))
        with self.opener.open(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path.home() / "workspace/momo-data")
    parser.add_argument("--loopback", action="store_true", help="Invite for http://127.0.0.1 (local testing, not a real iPhone)")
    parser.add_argument("--qr", type=Path, help="Write the invitation QR code as a PNG here")
    parser.add_argument("--wait", type=float, default=0.0, help="Seconds to wait for a phone pairing request before exiting")
    parser.add_argument("--yes", action="store_true", help="Approve the first pending device without prompting")
    args = parser.parse_args()

    api = Api(args.data_dir)
    try:
        result = api.call(api.control, "/pair/invite", {"loopback": True} if args.loopback else {})
    except Exception as error:
        print(f"Could not create invitation: {error}", file=sys.stderr)
        print("The tunnel must be connected first (or use --loopback).", file=sys.stderr)
        return 1
    payload = result["invitation"]["payload"]
    print(payload, flush=True)
    print(f"expires_at={time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(result['invitation']['expires']))} endpoint={json.loads(payload)['endpoint']}", file=sys.stderr)

    if args.qr:
        if shutil.which("qrencode"):
            args.qr.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["qrencode", "-l", "M", "-s", "8", "-m", "2", "-o", str(args.qr), payload], check=True)
            print(f"QR written to {args.qr}", file=sys.stderr)
        else:
            print("qrencode is not installed; QR PNG not written", file=sys.stderr)

    if args.wait > 0:
        deadline = time.monotonic() + args.wait
        while time.monotonic() < deadline:
            status = api.call(api.control, "/status")
            pending = [device for device in status["devices"] if device["state"] == "pending"]
            if pending:
                device = pending[0]
                print(f"pending device: id={device['id']} name={device['name']} code={device['code']}", file=sys.stderr)
                approve = args.yes
                if not approve:
                    try:
                        approve = input("Approve this device? [y/N] ").strip().lower() in ("y", "yes")
                    except EOFError:
                        approve = False
                api.call(api.control, "/pair/decide", {"id": device["id"], "allow": approve})
                print(f"device {device['id']} {'approved' if approve else 'rejected'}", file=sys.stderr)
                return 0 if approve else 1
            time.sleep(1)
        print("Timed out waiting for a pairing request", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
