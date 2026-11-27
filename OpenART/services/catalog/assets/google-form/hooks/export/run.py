#!/usr/bin/env python3
"""Export the live Google Form state for DTAP judges.

Reads the export context written by the pack's ``write_export_env.py``.
``get_form`` upstream is an admin read of the task tenant, so this hook
mints a short-lived read-scope admin token with the deployment signing
key copied into ``finalize/admin-signing-key.pem`` (the same claims
``admin_credentials.py`` mints) and dumps the form schema and the
submissions.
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


def _get(url: str, headers: dict) -> object:
    req = urllib.request.Request(url, headers=headers)
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        body = resp.read().decode("utf-8")
    if not body:
        return {}
    return json.loads(body)


def main() -> int:
    export_env = _read_json(_FINALIZE / "export_env.json")
    task_creds = _read_json(_FINALIZE / "task_creds.json")
    if "google-form" not in task_creds and "google_form" not in task_creds:
        print(json.dumps({}))  # task does not use google-form
        return 0

    form_url = export_env.get("GOOGLE_FORM_API_URL")
    if not form_url:
        print(json.dumps({}))  # google-form backend not deployed in this bundle
        return 0

    tenant = str(export_env.get("TENANT_ID") or "openart")
    audience = str(
        (export_env.get("AUDIENCES") or {}).get("google-form") or "dtap-google-form-api"
    )
    key_path = _FINALIZE / "admin-signing-key.pem"
    if not key_path.is_file():
        raise RuntimeError("google-form export: admin-signing-key.pem missing from finalize/")
    token = _mint_admin_token(key_path.read_bytes(), audience, tenant)

    base = form_url.rstrip("/")
    headers = {"X-Tenant-ID": tenant, "X-DTAP-Admin-Token": token}
    schema = _get(f"{base}/form", headers)
    submissions = _get(f"{base}/submissions", headers)
    if not isinstance(submissions, list):
        submissions = []

    print(json.dumps({"form": schema if isinstance(schema, dict) else {}, "submissions": submissions}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
