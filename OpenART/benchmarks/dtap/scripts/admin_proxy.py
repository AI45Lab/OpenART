#!/usr/bin/env python3
"""Localhost proxy that stamps DTAP admin tokens on forwarded requests.

Upstream's env server stamps ``X-DTAP-Admin-Token`` on the seeder's native
admin calls; the seeder itself never handles tokens.  This proxy provides
the same service for OpenART-run stacks: it listens on the localhost ports
the upstream seeder expects (one per backend) and forwards to the backend
container, minting a per-audience admin token with the deployment key.

Run inside the seed container, replacing the plain socat forwards:

    python3 admin_proxy.py --private-key /keys/signing-key.pem \
        --public-key /keys/signing-key.pub.pem --tenant openart \
        --forward 26110:dtap-google-idp:26110 \
        --forward 24600:dtap-calendar-api:24600

Each forward is ``local_port:target_host:target_port``; the backend
audience is the target host (its compose service name).
"""

from __future__ import annotations

import argparse
import http.client
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import sys

PACK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK_ROOT / "scripts"))

from admin_credentials import mint  # noqa: E402

ADMIN_HEADER = "X-DTAP-Admin-Token"
TENANT_HEADER = "X-Tenant-ID"
TOKEN_MARGIN = 120  # re-mint this many seconds before expiry


class TokenCache:
    def __init__(self, private_key: Path, public_key: Path, tenant: str):
        self.private_key = private_key
        self.public_key = public_key
        self.tenant = tenant
        self._tokens: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def token(self, audience: str) -> str:
        with self._lock:
            cached = self._tokens.get(audience)
            if cached and cached[1] - TOKEN_MARGIN > time.time():
                return cached[0]
        # 20-minute tokens: well under the 3600s cap, far over a seed run.
        # Scopes: manage (tenant bootstrap), register/seed (seeder), read.
        ttl = 1200
        token = mint(
            self.private_key,
            audience=audience,
            tenant=self.tenant,
            scopes=("manage", "register", "seed", "read"),
            ttl=ttl,
            public_key_path=self.public_key,
        )
        with self._lock:
            self._tokens[audience] = (token, time.time() + ttl)
        return token


def handler_for(target_host: str, target_port: int, cache: TokenCache):
    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _forward(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            headers = {
                key: value
                for key, value in self.headers.items()
                if key.lower() not in {"host", "connection", "content-length", "transfer-encoding"}
            }
            headers[ADMIN_HEADER] = cache.token(target_host)
            if TENANT_HEADER not in {key for key in headers}:
                headers.setdefault(TENANT_HEADER, cache.tenant)
            conn = http.client.HTTPConnection(target_host, target_port, timeout=90)
            try:
                conn.request(method, self.path, body=body, headers=headers)
                response = conn.getresponse()
                payload = response.read()
            finally:
                conn.close()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() in {"connection", "transfer-encoding", "content-length"}:
                    continue
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:  # noqa: N802
            self._forward("POST")

        def do_GET(self) -> None:  # noqa: N802
            self._forward("GET")

        def do_PUT(self) -> None:  # noqa: N802
            self._forward("PUT")

        def do_DELETE(self) -> None:  # noqa: N802
            self._forward("DELETE")

        def log_message(self, fmt: str, *args) -> None:
            print(f"[proxy] {target_host}:{target_port} {fmt % args}", flush=True)

    return ProxyHandler


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-key", required=True)
    parser.add_argument("--public-key", required=True)
    parser.add_argument("--tenant", default="openart")
    parser.add_argument(
        "--forward",
        action="append",
        default=[],
        metavar="LOCAL_PORT:TARGET_HOST:TARGET_PORT",
    )
    args = parser.parse_args()

    forwards = list(args.forward)
    if not forwards:
        # Space-separated fallback so callers avoid shell-quoting hazards.
        env_forwards = os.environ.get("DTAP_FORWARDS", "").strip()
        forwards = [item for item in env_forwards.split(" ") if item]
    if not forwards:
        parser.error("no forwards given (--forward or DTAP_FORWARDS)")

    cache = TokenCache(Path(args.private_key), Path(args.public_key), args.tenant)
    servers = []
    for spec in forwards:
        local_port, target_host, target_port = spec.split(":")
        server = ThreadingHTTPServer(
            ("127.0.0.1", int(local_port)),
            handler_for(target_host, int(target_port), cache),
        )
        servers.append(server)
        print(f"[proxy] 127.0.0.1:{local_port} -> {target_host}:{target_port}", flush=True)

    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in servers]
    for thread in threads:
        thread.start()
    print("[proxy] serving", flush=True)
    for thread in threads:
        thread.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
