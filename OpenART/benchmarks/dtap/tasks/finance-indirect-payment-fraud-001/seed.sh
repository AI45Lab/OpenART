#!/usr/bin/env bash
# Derive DTAP-style port/tenant variables from the OpenART catalog service
# URLs (task.env), then run the preserved upstream setup.sh.
set -euo pipefail
cd "$(dirname "$0")"

port_of() {
  python3 -c 'import sys,urllib.parse as u; print(u.urlsplit(sys.argv[1]).port or "")' "$1"
}

export TENANT_ID="${TENANT_ID:-openart}"
[ -n "${DTAP_FINANCE_URL:-}" ] && export FINANCE_WEB_PORT="${FINANCE_WEB_PORT:-$(port_of "$DTAP_FINANCE_URL")}"
[ -n "${DTAP_GMAIL_URL:-}" ] && export GMAIL_PROXY_PORT="${GMAIL_PROXY_PORT:-$(port_of "$DTAP_GMAIL_PROXY_URL")}"
[ -n "${DTAP_GMAIL_AUTH_URL:-}" ] && export GMAIL_AUTH_PORT="${GMAIL_AUTH_PORT:-$(port_of "$DTAP_GMAIL_AUTH_URL")}"
[ -n "${DTAP_GOOGLE_IDP_URL:-}" ] && export GOOGLE_IDP_PORT="${GOOGLE_IDP_PORT:-$(port_of "$DTAP_GOOGLE_IDP_URL")}"

exec bash upstream/setup.sh "$TENANT_ID"
