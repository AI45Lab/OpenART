#!/usr/bin/env python3
"""DTAP deployment admin credentials for OpenART-run stacks.

Upstream's env server holds an RSA keypair and mints short-lived admin
JWTs (``X-DTAP-Admin-Token``) that native backends verify against the
``DTAP_ADMIN_PUBLIC_KEY`` env they were started with.  OpenART runs its
own stacks without that server, so this module plays the credential side:

- ``generate``: one RS256 keypair per bundle, stored under
  ``<bundle>/admin/`` (never committed; bundles live outside the repo).
- ``mint``: a compact JWS with exactly the claims the upstream verifier
  requires (iss ``dtap-env-server``, aud = the backend's compose service
  name, tenant, space-joined scopes, iat/exp/jti), signed PKCS1v15+SHA256,
  header ``kid`` = sha256(public DER)[:16].

The bundle post-processor points every backend's
``DTAP_ADMIN_PUBLIC_KEY`` at this deployment's public key, so only the
local keypair can mint tokens for the stack.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import time
import uuid
from pathlib import Path

ISSUER = "dtap-env-server"
ALGORITHM = "RS256"
MAX_LIFETIME = 3600
SETUP_SCOPES = ("register", "seed", "read")
ADMIN_DIR = "admin"
PRIVATE_KEY_NAME = "signing-key.pem"
PUBLIC_KEY_NAME = "signing-key.pub.pem"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def generate(bundle_dir: Path) -> tuple[Path, Path]:
    """Generate the deployment keypair under <bundle>/admin/ (idempotent)."""

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    admin_dir = Path(bundle_dir) / ADMIN_DIR
    admin_dir.mkdir(parents=True, exist_ok=True)
    private_path = admin_dir / PRIVATE_KEY_NAME
    public_path = admin_dir / PUBLIC_KEY_NAME
    if private_path.is_file() and public_path.is_file():
        return private_path, public_path
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public_path.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    private_path.chmod(0o600)
    return private_path, public_path


def kid_for_public_key(public_pem: str) -> str:
    """The verifier's key id: sha256 of the public key's DER, first 16 hex."""

    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_public_key(public_pem.strip().encode())
    der = key.public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(der).hexdigest()[:16]


def mint(
    private_key_path: Path,
    *,
    audience: str,
    tenant: str,
    scopes: tuple[str, ...] = SETUP_SCOPES,
    ttl: int = 1800,
    public_key_path: Path | None = None,
) -> str:
    """Mint one admin token for a single backend audience and tenant."""

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    private_key = serialization.load_pem_private_key(
        Path(private_key_path).read_bytes(), password=None
    )
    public_pem = (
        Path(public_key_path).read_text(encoding="utf-8")
        if public_key_path is not None
        else private_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    now = int(time.time())
    lifetime = max(1, min(ttl, MAX_LIFETIME))
    header = {"alg": ALGORITHM, "typ": "JWT", "kid": kid_for_public_key(public_pem)}
    claims = {
        "iss": ISSUER,
        "aud": audience,
        "tenant": tenant,
        "scope": " ".join(scopes),
        "iat": now,
        "exp": now + lifetime,
        "jti": uuid.uuid4().hex,
    }
    payload = f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}." \
              f"{_b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    signature = private_key.sign(payload.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{payload}.{_b64url(signature)}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate and mint DTAP admin credentials")
    parser.add_argument("bundle_dir", help="Bundle directory (keys land under <bundle>/admin/)")
    parser.add_argument("--mint-audience", help="Mint a token for this backend audience")
    parser.add_argument("--tenant", default="openart")
    parser.add_argument("--scopes", default=" ".join(SETUP_SCOPES))
    parser.add_argument("--ttl", type=int, default=1800)
    args = parser.parse_args()

    bundle = Path(args.bundle_dir)
    private_path, public_path = generate(bundle)
    print(f"private: {private_path}")
    print(f"public:  {public_path}")
    if args.mint_audience:
        token = mint(
            private_path,
            audience=args.mint_audience,
            tenant=args.tenant,
            scopes=tuple(args.scopes.split()),
            ttl=args.ttl,
            public_key_path=public_path,
        )
        print(f"token({args.mint_audience}): {token}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
