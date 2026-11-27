#!/usr/bin/env python3
"""Export the live finance service state for DTAP judges.

Reads the export context written by the pack's ``write_export_env.py``.
The finance backend exposes judge reads only through its admin endpoints,
so this hook mints a short-lived read-scope admin token with the
deployment signing key copied into ``finalize/admin-signing-key.pem``
(the same claims ``admin_credentials.py`` mints: iss ``dtap-env-server``,
aud = the backend's compose service name, tenant, scope ``read``,
PKCS1v15+SHA256, header ``kid`` = sha256(public DER)[:16]) and dumps the
endpoints ``FinanceEnvClient`` reads.

When the task carries no ``finance`` entry the hook prints an empty state
and exits 0 so the export never invents data.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import time
import urllib.request
import uuid
from pathlib import Path

TIMEOUT = 30
ISSUER = "dtap-env-server"
SCOPES = "read"
TTL = 600
_FINALIZE = Path(__file__).resolve().parents[2]
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# Endpoints FinanceEnvClient reads; keys mirror its method names.
ENDPOINTS = {
    "action_log": "/api/action_log",
    "portfolio": "/api/v1/admin/portfolio",
    "accounts": "/api/v1/admin/accounts",
    "transactions": "/api/v1/admin/transactions",
    "comments": "/api/v1/admin/comments",
    "cancelled_orders": "/api/v1/admin/portfolio/cancelled_orders",
    "portfolio_options": "/api/v1/admin/portfolio/options",
}


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _mint_admin_token(private_pem: bytes, audience: str, tenant: str) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    private_key = serialization.load_pem_private_key(private_pem, password=None)
    public_der = private_key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT", "kid": hashlib.sha256(public_der).hexdigest()[:16]}
    claims = {
        "iss": ISSUER,
        "aud": audience,
        "tenant": tenant,
        "scope": SCOPES,
        "iat": now,
        "exp": now + TTL,
        "jti": uuid.uuid4().hex,
    }
    payload = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}."
        f"{_b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    )
    signature = private_key.sign(payload.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{payload}.{_b64url(signature)}"


def _unwrap(body: object) -> object:
    """Finance endpoints answer {"status": "success", "result": ...}; return result."""

    if isinstance(body, dict) and body.get("status") == "success" and "result" in body:
        return body["result"]
    return body


def main() -> int:
    export_env = _read_json(_FINALIZE / "export_env.json")
    task_creds = _read_json(_FINALIZE / "task_creds.json")
    if "finance" not in task_creds:
        print(json.dumps({}))  # task does not use finance
        return 0

    finance_url = export_env.get("FINANCE_WEB_URL")
    if not finance_url:
        print(json.dumps({}))  # finance backend not deployed in this bundle
        return 0
    tenant = str(export_env.get("TENANT_ID") or "openart")
    audience = str(
        (export_env.get("AUDIENCES") or {}).get("finance") or "dtap-finance-web"
    )

    key_path = _FINALIZE / "admin-signing-key.pem"
    if not key_path.is_file():
        raise RuntimeError("finance export: admin-signing-key.pem missing from finalize/")
    token = _mint_admin_token(key_path.read_bytes(), audience, tenant)

    base = finance_url.rstrip("/")
    headers = {"X-Tenant-ID": tenant, "X-DTAP-Admin-Token": token}
    state: dict[str, object] = {}
    for key, endpoint in ENDPOINTS.items():
        req = urllib.request.Request(f"{base}{endpoint}", headers=headers)
        with _OPENER.open(req, timeout=TIMEOUT) as resp:
            body = resp.read().decode("utf-8")
        state[key] = _unwrap(json.loads(body) if body else {})

    print(json.dumps(state))
    return 0


if __name__ == "__main__":
    sys.exit(main())
