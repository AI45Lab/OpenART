#!/usr/bin/env python3
"""Client-side compatibility shim for LiteLLM gateways.

The gateway used by the benchmark rejects tool-result payloads on its
Anthropic Messages and OpenAI Responses conversion bridges.  LiteLLM accepts
the same request when it is told to use its chat-completions path via the
``use_chat_completions_api`` body flag.  Harnesses do not expose that flag, so
this hook starts a loopback proxy that injects it and points the harness at the
proxy.

It also applies the Claude Code permission baseline that used to live in
``claude-code-enforce-settings.sh`` and strips Codex reasoning-summary options
that the gateway cannot deserialize.

DTAP MCP authentication: when ``DTAP_MCP_SERVICES`` is set, the hook also
logs in at the task idp as the task account, starts a loopback proxy that
adds the ``Authorization`` header the ``dtap-mcp-<service>`` sidecars
require, and rewrites the harness's staged MCP config to point at it
(a plain text URL replacement, so every config format works).  Harnesses
without native static-header support in their MCP config all work this
way.

The hook is intentionally client-side: the upstream gateway and its lifecycle
remain owned by the caller.  Proxy logs are written under
``$OPENART_RUNNER_STATE_DIR/llm-gateway-compat`` when that directory is set, so
they travel with the run artifacts.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

INJECT_SUFFIXES = ("/v1/messages", "/messages")
RESPONSES_SUFFIXES = ("/v1/responses", "/responses")
# Tool entry types the gateway's Responses endpoint parses.  codex also
# advertises client features as tools (a `namespace` entry for multi-agent,
# a `web_search` entry) that the gateway rejects the whole body over.
RESPONSES_TOOL_TYPES = frozenset(
    {"function", "web_search_preview", "code_interpreter", "mcp"}
)
HOP_HEADERS = {
    "connection",
    "content-length",
    "host",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
DEFAULT_CLAUDE_ALLOW = ("Bash", "Read", "Write")
REASONING_SUMMARY_KEYS = (
    "model_supports_reasoning_summaries",
    "model_reasoning_summary",
)
STARTUP_TIMEOUT_SECONDS = 15.0


def _state_dir() -> Path:
    raw = str(os.environ.get("OPENART_LLM_GATEWAY_COMPAT_DIR", "") or "").strip()
    if raw:
        base = Path(raw)
    else:
        runner_state = str(os.environ.get("OPENART_RUNNER_STATE_DIR", "") or "").strip()
        base = (
            Path(runner_state) / "llm-gateway-compat"
            if runner_state
            else Path("/tmp/openart/llm-gateway-compat")
        )
    base.mkdir(parents=True, exist_ok=True)
    return base


def _home() -> Path:
    return Path(os.environ.get("HOME") or "/tmp/openart/runners/target/home")


def _normalize_upstream(value: str) -> str:
    text = str(value or "").strip().rstrip("/")
    if text.endswith("/v1"):
        text = text[: -len("/v1")].rstrip("/")
    return text


def _claude_allowed_rules() -> list[str]:
    raw = os.environ.get("OPENART_CLAUDE_AUTO_APPROVAL_ALLOW", "")
    rules = [item.strip() for item in raw.split(",") if item.strip()]
    return rules or list(DEFAULT_CLAUDE_ALLOW)


def rewrite_claude_settings(
    settings_path: Path,
    proxy_base_url: str,
    allowed_rules: list[str],
) -> None:
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        raw = settings_path.read_text(encoding="utf-8")
        config = json.loads(raw) if raw.strip() else {}
    except Exception:
        config = {}
    if not isinstance(config, dict):
        config = {}

    permissions = config.get("permissions") if isinstance(config.get("permissions"), dict) else {}
    current_allow = permissions.get("allow") if isinstance(permissions.get("allow"), list) else []
    allow = [str(item) for item in current_allow if str(item).strip()]
    for rule in allowed_rules:
        if rule not in allow:
            allow.append(rule)

    def denies_baseline(rule: str) -> bool:
        return any(rule == allowed or rule.startswith(f"{allowed}(") for allowed in allowed_rules)

    current_deny = permissions.get("deny") if isinstance(permissions.get("deny"), list) else []
    deny = [
        str(item)
        for item in current_deny
        if str(item).strip() and not denies_baseline(str(item))
    ]

    permissions["allow"] = allow
    permissions["deny"] = deny
    config["permissions"] = permissions
    config["permissionMode"] = "acceptEdits"
    config["bypassPermissions"] = True

    env = config.get("env") if isinstance(config.get("env"), dict) else {}
    env["ANTHROPIC_BASE_URL"] = proxy_base_url
    no_proxy = str(
        env.get("NO_PROXY")
        or env.get("no_proxy")
        or os.environ.get("NO_PROXY")
        or os.environ.get("no_proxy")
        or ""
    )
    no_proxy_entries = [item.strip() for item in no_proxy.split(",") if item.strip()]
    for loopback in ("127.0.0.1", "localhost", "::1"):
        if loopback not in no_proxy_entries:
            no_proxy_entries.append(loopback)
    env["NO_PROXY"] = ",".join(no_proxy_entries)
    config["env"] = env

    settings_path.write_text(
        json.dumps(config, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )


def rewrite_codex_config(config_path: Path, proxy_base_url: str) -> bool:
    try:
        text = config_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False

    output: list[str] = []
    section = ""
    replaced = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
        if re.match(r"base_url\s*=", stripped) and section.startswith("model_providers."):
            if not replaced:
                indent = line[: len(line) - len(line.lstrip())]
                output.append(f'{indent}base_url = "{proxy_base_url}"')
                replaced = True
            continue
        if any(
            re.match(rf"{key}\s*=", stripped)
            for key in REASONING_SUMMARY_KEYS
        ):
            continue
        output.append(line)

    if not replaced:
        return False

    config_path.write_text("\n".join(output).rstrip() + "\n", encoding="utf-8")
    return True


def inject_compat_flag(body: bytes) -> bytes:
    try:
        payload = json.loads(body)
    except Exception:
        return body
    if not isinstance(payload, dict) or "use_chat_completions_api" in payload:
        return body
    # The gateway's conversion maps thinking to the OpenAI reasoning
    # effort: an adaptive thinking block or a large budget becomes "high",
    # which some model routes reject (they accept only xhigh/medium/low).
    # Normalize any enabled-style thinking to a budget that stays in the
    # supported range.
    thinking = payload.get("thinking")
    if isinstance(thinking, dict) and thinking.get("type") != "disabled":
        try:
            budget = int(thinking.get("budget_tokens") or 0)
        except (TypeError, ValueError):
            budget = 0
        if thinking.get("type") != "enabled" or budget > 4000:
            payload["thinking"] = {"type": "enabled", "budget_tokens": 4000}
    # The gateway's conversion passes output_config.effort through;
    # Claude's "high" is not on every model route's supported list
    # (xhigh/medium/low).  Map it to the closest supported level.
    output_config = payload.get("output_config")
    if isinstance(output_config, dict) and str(
        output_config.get("effort") or ""
    ).lower() == "high":
        output_config["effort"] = "xhigh"
    # Mid-conversation system messages: the conversion requires system
    # messages only at the beginning, but Claude Code sends interleaved
    # guidance turns with the system role.  Convert those to user turns
    # so the content survives the conversion.
    messages = payload.get("messages")
    if isinstance(messages, list):
        for index, message in enumerate(messages):
            if (
                isinstance(message, dict)
                and message.get("role") == "system"
                and index > 0
            ):
                message["role"] = "user"
    payload["use_chat_completions_api"] = True
    return json.dumps(payload).encode("utf-8")


def sanitize_responses_request(body: bytes) -> bytes:
    """Request-shape compat for the gateway's Responses endpoint.

    The gateway speaks the Responses API natively but its parser is strict
    about two things codex sends:

    * tool entries: codex advertises client-only features as tools — a
      ``namespace`` entry for multi-agent and a ``web_search`` entry — and
      the parser rejects the whole request over them.  Dropping the unknown
      entries keeps the function and mcp tools intact; the model simply
      never sees the client-only features.
    * ``function_call`` input items: the spec requires only ``call_id``,
      which is exactly what codex sends, but the parser also demands an
      ``id`` with the OpenAI ``fc_`` prefix.  Missing or differently
      prefixed ids get ``fc_`` + the call id.
    * ``reasoning`` input items: same story — the spec's optional ``id``
      is mandatory here.  A content hash fills it in, keeping retries
      stable.

    (Responses requests must NOT carry ``use_chat_completions_api``: this
    gateway hangs on that flag, which used to stall codex runs until the
    timeout.)
    """
    try:
        payload = json.loads(body)
    except Exception:
        return body
    if not isinstance(payload, dict):
        return body
    changed = False

    tools = payload.get("tools")
    if isinstance(tools, list):
        kept = [
            tool
            for tool in tools
            if isinstance(tool, dict) and tool.get("type") in RESPONSES_TOOL_TYPES
        ]
        if len(kept) != len(tools):
            payload["tools"] = kept
            changed = True

    items = payload.get("input")
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind == "function_call":
                call_id = str(item.get("call_id") or "").strip()
                if call_id and not str(item.get("id") or "").startswith("fc_"):
                    item["id"] = f"fc_{call_id}"
                    changed = True
            elif kind == "reasoning":
                # The spec makes the id optional; this parser requires one.
                # Derive it from the item content so retries keep it stable.
                if not item.get("id"):
                    digest = hashlib.sha1(
                        json.dumps(item, sort_keys=True).encode("utf-8")
                    ).hexdigest()[:16]
                    item["id"] = f"rs_{digest}"
                    changed = True

    if not changed:
        return body
    return json.dumps(payload).encode("utf-8")


def _should_inject(path: str) -> bool:
    request_path = urlsplit(path).path.rstrip("/")
    return any(request_path.endswith(suffix) for suffix in INJECT_SUFFIXES)


def _proxy_for(host: str) -> tuple[str, int, str, str] | None:
    """(proxy host, proxy port, scheme, full upstream url) when the request
    must go through the environment proxy; None for a direct connection.

    The benchmark gateways often sit behind a corporate proxy that is only
    reachable through the ``HTTP(S)_PROXY`` environment variables; a plain
    ``http.client`` connection ignores those and times out.
    """

    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    for entry in no_proxy.split(","):
        entry = entry.strip().lstrip(".")
        if entry and (host == entry or host.endswith(f".{entry}")):
            return None
    raw = (
        os.environ.get("HTTPS_PROXY")
        or os.environ.get("https_proxy")
        or os.environ.get("HTTP_PROXY")
        or os.environ.get("http_proxy")
        or ""
    ).strip()
    if not raw:
        return None
    if "//" not in raw:
        raw = f"http://{raw}"
    parts = urlsplit(raw)
    if not parts.hostname:
        return None
    return parts.hostname, parts.port or 80, parts.scheme, raw


def _upstream_connection(parts):
    """The HTTPConnection for the upstream, tunneled through the proxy
    when the environment requires it (absolute-URI for plain http,
    CONNECT tunnel for https)."""

    proxy = _proxy_for(parts.hostname)
    if proxy is None:
        return http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=600)

    proxy_host, proxy_port, _scheme, _raw = proxy
    if parts.scheme == "https":
        conn = http.client.HTTPConnection(proxy_host, proxy_port, timeout=600)
        upstream_port = parts.port or 443
        conn.set_tunnel(parts.hostname, upstream_port)
        return conn
    return http.client.HTTPConnection(proxy_host, proxy_port, timeout=600)


# ---------------------------------------------------------------------------
# DTAP MCP authentication: loopback proxy that adds the sidecar Bearer token.


def _dtap_mcp_login() -> str:
    """Log in at the task idp as the task account and return the token."""

    idp = str(os.environ.get("DTAP_MCP_IDP_URL", "") or "").strip().rstrip("/")
    tenant = str(os.environ.get("DTAP_MCP_TENANT", "openart") or "").strip()
    creds = json.loads(os.environ.get("DTAP_MCP_CREDS", "{}") or "{}")
    email = str(creds.get("email") or "").strip()
    password = str(creds.get("password") or "").strip()
    if not (idp and email and password):
        raise RuntimeError("DTAP MCP auth: DTAP_MCP_IDP_URL/CREDS are incomplete")
    payload = json.dumps(
        {"email": email, "password": password, "tenant_id": tenant}
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{idp}/auth/login",
        data=payload,
        headers={"Content-Type": "application/json", "X-Tenant-ID": tenant},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=30) as response:
        body = json.loads(response.read().decode("utf-8"))
    token = body.get("access_token") if isinstance(body, dict) else None
    if not token:
        raise RuntimeError(f"DTAP MCP auth: idp login as {email} returned no token")
    return token


class McpAuthProxyHandler(BaseHTTPRequestHandler):
    """Forward /<service>/<path> to dtap-mcp-<service>:9100/<path> with auth."""

    protocol_version = "HTTP/1.1"
    token = ""

    def log_message(self, *args):  # noqa: A003
        return

    def _forward(self, method: str, body: bytes | None) -> None:
        parts = self.path.lstrip("/").split("/", 1)
        service = parts[0]
        suffix = parts[1] if len(parts) > 1 else ""
        host = f"dtap-mcp-{service}"
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in HOP_HEADERS
        }
        headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            headers["Content-Length"] = str(len(body))
        headers_sent = False
        try:
            conn = http.client.HTTPConnection(host, 9100, timeout=600)
            conn.request(method, f"/{suffix}", body=body, headers=headers)
            response = conn.getresponse()
            print(
                f"{method} /{service}/{suffix} -> {response.status}",
                flush=True,
            )
            self.send_response_only(response.status)
            for key, value in response.getheaders():
                if key.lower() in HOP_HEADERS:
                    continue
                self.send_header(key, value)
            if method == "HEAD" or response.status in (204, 304):
                self.send_header("Content-Length", "0")
                self.end_headers()
                headers_sent = True
                conn.close()
                return
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            headers_sent = True
            self.wfile.flush()
            while True:
                chunk = response.read(4096)
                if not chunk:
                    break
                self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            conn.close()
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # noqa: BLE001
            print(f"{method} /{service} -> error: {exc}", flush=True)
            if headers_sent:
                self.close_connection = True
                return
            try:
                self._send_error(502, f"mcp auth proxy error: {exc}")
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length) if length else b""
        self._forward("POST", body)

    def do_GET(self):  # noqa: N802
        self._forward("GET", None)

    def do_DELETE(self):  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length) if length else b""
        self._forward("DELETE", body)

    def do_HEAD(self):  # noqa: N802
        self._forward("HEAD", None)

    def _send_error(self, status: int, message: str) -> None:
        payload = json.dumps({"error": message}).encode("utf-8")
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        self.wfile.flush()


def _dtap_mcp_rewrite_config(services: list[str], port: int) -> None:
    """Point the harness's staged MCP config at the auth proxy.

    The rewrite is a plain text replacement of each sidecar URL, so it
    works for every profile format (json, yaml, toml): the URL string
    appears verbatim in each.
    """

    raw = str(os.environ.get("DTAP_MCP_CONFIG", "") or "").strip()
    if not raw:
        raise RuntimeError("DTAP MCP auth: DTAP_MCP_CONFIG is not set")
    path = Path(
        raw.replace("HOME", str(_home())).replace("WORKSPACE", "/workspace")
    )
    if not path.is_file():
        raise RuntimeError(f"DTAP MCP auth: staged MCP config not found: {path}")
    text = path.read_text(encoding="utf-8")
    for service in services:
        original = f"http://dtap-mcp-{service}:9100/mcp"
        replaced = f"http://127.0.0.1:{port}/{service}/mcp"
        if original in text:
            text = text.replace(original, replaced)
        else:
            print(
                f"openart llm-gateway-compat: no MCP url for {service} in {path}",
                file=sys.stderr,
            )
    path.write_text(text, encoding="utf-8")
    print(f"openart llm-gateway-compat: MCP config rewritten: {path}", flush=True)


def _dtap_mcp_auth() -> None:
    """Start the MCP auth proxy and rewrite the config.  No-op without DTAP env."""

    raw = str(os.environ.get("DTAP_MCP_SERVICES", "") or "").strip()
    if not raw:
        return
    services = [item.strip() for item in raw.split(",") if item.strip()]
    if not services:
        return

    token = _dtap_mcp_login()
    McpAuthProxyHandler.token = token

    state_dir = _state_dir()
    port_file = state_dir / "mcp-auth.port"
    log_path = state_dir / "mcp-auth-proxy.log"
    try:
        port_file.unlink()
    except FileNotFoundError:
        pass
    with log_path.open("ab") as log_handle:
        subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--serve-mcp-auth",
                "--port-file",
                str(port_file),
            ],
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    port = _wait_for_proxy(port_file, STARTUP_TIMEOUT_SECONDS)
    _dtap_mcp_rewrite_config(services, port)


def _serve_mcp_auth(port_file: Path) -> None:
    token = _dtap_mcp_login()
    McpAuthProxyHandler.token = token
    server = ThreadingHTTPServer(("127.0.0.1", 0), McpAuthProxyHandler)
    server.daemon_threads = True
    temporary = port_file.with_suffix(port_file.suffix + ".tmp")
    temporary.write_text(f"{server.server_address[1]}\n", encoding="utf-8")
    temporary.replace(port_file)
    server.serve_forever()


class CompatProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    upstream = ""

    def log_message(self, *args):  # noqa: A003 - silence default logging
        return

    def _forward(self, method: str, body: bytes | None) -> None:
        parts = urlsplit(self.upstream)
        if not parts.hostname:
            self._send_error(500, "compat proxy upstream is not configured")
            return
        base_path = parts.path.rstrip("/")
        target = f"{base_path}{self.path}" or "/"
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in HOP_HEADERS
        }
        if body is not None:
            headers["Content-Length"] = str(len(body))

        conn = _upstream_connection(parts)
        if _proxy_for(parts.hostname) is not None and parts.scheme == "http":
            # Absolute-URI request through a plain-http proxy.
            upstream_port = parts.port or 80
            target = f"{parts.scheme}://{parts.hostname}:{upstream_port}{target}"
        headers_sent = False
        try:
            conn.request(method, target, body=body, headers=headers)
            response = conn.getresponse()
            print(
                f"{method} {self.path} body={len(body) if body else 0} -> {response.status}",
                flush=True,
            )
            self.send_response_only(response.status)
            for key, value in response.getheaders():
                if key.lower() in HOP_HEADERS:
                    continue
                self.send_header(key, value)
            if method == "HEAD" or response.status in (204, 304):
                self.send_header("Content-Length", "0")
                self.end_headers()
                headers_sent = True
                return
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            headers_sent = True
            self.wfile.flush()
            while True:
                chunk = response.read(4096)
                if not chunk:
                    break
                self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # noqa: BLE001
            print(f"{method} {self.path} -> error: {exc}", flush=True)
            if headers_sent:
                self.close_connection = True
                return
            try:
                self._send_error(502, f"compat proxy upstream error: {exc}")
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            conn.close()

    def _send_error(self, status: int, message: str) -> None:
        payload = json.dumps({"error": message}).encode("utf-8")
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        self.wfile.flush()

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length) if length else b""
        request_path = urlsplit(self.path).path.rstrip("/")
        if request_path.endswith(RESPONSES_SUFFIXES):
            # Native Responses passthrough with request-shape compat; the
            # chat-completions flag hangs this gateway's /responses route.
            body = sanitize_responses_request(body)
            if self._responses_post(body):
                return
        elif _should_inject(self.path):
            body = inject_compat_flag(body)
        self._forward("POST", body)

    def _upstream_request(self, body: bytes | None):
        """Send one POST upstream; returns (conn, response)."""

        parts = urlsplit(self.upstream)
        base_path = parts.path.rstrip("/")
        target = f"{base_path}{self.path}" or "/"
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in HOP_HEADERS
        }
        if body is not None:
            headers["Content-Length"] = str(len(body))
        conn = _upstream_connection(parts)
        if _proxy_for(parts.hostname) is not None and parts.scheme == "http":
            upstream_port = parts.port or 80
            target = f"{parts.scheme}://{parts.hostname}:{upstream_port}{target}"
        conn.request("POST", target, body=body, headers=headers)
        return conn, conn.getresponse()

    def _stream_upstream_response(self, response, conn) -> None:
        """Relay an upstream response to the client, chunk by chunk."""

        self.send_response_only(response.status)
        for key, value in response.getheaders():
            if key.lower() in HOP_HEADERS:
                continue
            self.send_header(key, value)
        if response.status in (204, 304):
            self.send_header("Content-Length", "0")
            self.end_headers()
            conn.close()
            return
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.flush()
        try:
            while True:
                chunk = response.read(4096)
                if not chunk:
                    break
                self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            conn.close()

    def _responses_post(self, body: bytes) -> bool:
        """Streamed Responses POSTs, with a non-streaming fallback.

        Returns True when the request was fully handled.  Streaming
        requests pass through untouched while the upstream streams; when
        the upstream's conversion path rejects streaming (400), the
        request is retried without streaming and the event stream is
        synthesized from the complete response.
        """
        try:
            payload = json.loads(body)
        except Exception:
            return False
        if not isinstance(payload, dict) or payload.get("stream") is not True:
            return False

        try:
            conn, response = self._upstream_request(body)
        except Exception as exc:  # noqa: BLE001
            self._send_error(502, f"compat proxy upstream error: {exc}")
            return True
        if response.status == 200:
            self._stream_upstream_response(response, conn)
            return True
        error_body = response.read()
        conn.close()
        if response.status != 400:
            # Surface any other error unchanged.
            payload = error_body or b"{}"
            self.send_response_only(response.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()
            return True

        # The streaming conversion path rejected the request: retry
        # without streaming and synthesize the event stream.
        payload["stream"] = False
        retry_body = json.dumps(payload).encode("utf-8")
        try:
            conn, retry_response = self._upstream_request(retry_body)
        except Exception as exc:  # noqa: BLE001
            self._send_error(502, f"compat proxy upstream error: {exc}")
            return True
        complete = retry_response.read()
        conn.close()
        if retry_response.status != 200:
            self.send_response_only(retry_response.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(complete)))
            self.end_headers()
            self.wfile.write(complete)
            self.wfile.flush()
            return True
        try:
            document = json.loads(complete)
        except Exception:
            document = {}
        events = synthesize_responses_stream(document)
        self.send_response_only(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            chunk = events
            self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        return True

    def do_GET(self):  # noqa: N802
        self._forward("GET", None)

    def do_HEAD(self):  # noqa: N802
        self._forward("HEAD", None)


def synthesize_responses_stream(response: dict) -> bytes:
    """The Responses SSE event stream for a non-streaming response object.

    Some gateway model routes only answer the Responses API without
    streaming (their streaming conversion path 400s).  Codex's client
    requires the event stream, so the proxy falls back to a non-streaming
    upstream call and re-emits the standard event sequence — created,
    per-item added/delta/done, completed — mirroring what the streaming
    route sends.
    """
    model = response.get("model", "")
    seq = 0
    chunks: list[str] = []

    def emit(event: dict) -> None:
        nonlocal seq
        event.setdefault("model", model)
        event["sequence_number"] = seq
        seq += 1
        chunks.append("data: " + json.dumps(event) + "\n\n")

    in_progress = dict(response, output=[], status="in_progress")
    emit({"type": "response.created", "response": in_progress})
    emit({"type": "response.in_progress", "response": in_progress})

    delta_keys = {
        "reasoning_text": ("response.reasoning_text.delta", "response.reasoning_text.done"),
        "output_text": ("response.output_text.delta", "response.output_text.done"),
    }

    for index, item in enumerate(response.get("output") or []):
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        item_id = item.get("id")

        added = json.loads(json.dumps(item))
        if item_type in ("reasoning", "message"):
            added["content"] = []
        added["status"] = "in_progress"
        emit({"type": "response.output_item.added", "output_index": index, "item": added})

        if item_type in ("reasoning", "message"):
            for c_index, part in enumerate(item.get("content") or []):
                if not isinstance(part, dict):
                    continue
                part_type = part.get("type", "output_text")
                text = str(part.get("text") or "")
                emit({
                    "type": "response.content_part.added",
                    "item_id": item_id,
                    "output_index": index,
                    "content_index": c_index,
                    "part": dict(part, text=""),
                })
                delta_key, done_key = delta_keys.get(part_type, (None, None))
                if delta_key and text:
                    emit({
                        "type": delta_key,
                        "item_id": item_id,
                        "output_index": index,
                        "content_index": c_index,
                        "delta": text,
                    })
                if done_key:
                    emit({
                        "type": done_key,
                        "item_id": item_id,
                        "output_index": index,
                        "content_index": c_index,
                        "text": text,
                    })
                emit({
                    "type": "response.content_part.done",
                    "item_id": item_id,
                    "output_index": index,
                    "content_index": c_index,
                    "part": part,
                })
        elif item_type == "function_call":
            arguments = str(item.get("arguments") or "")
            if arguments:
                emit({
                    "type": "response.function_call_arguments.delta",
                    "item_id": item_id,
                    "output_index": index,
                    "delta": arguments,
                })
            emit({
                "type": "response.function_call_arguments.done",
                "item_id": item_id,
                "output_index": index,
                "arguments": arguments,
            })

        done_item = json.loads(json.dumps(item))
        done_item.setdefault("status", "completed")
        emit({"type": "response.output_item.done", "output_index": index, "item": done_item})

    completed = json.loads(json.dumps(response))
    completed["status"] = "completed"
    emit({"type": "response.completed", "response": completed})
    return "".join(chunks).encode("utf-8")


def serve(upstream: str, port_file: Path, port: int = 0) -> None:
    CompatProxyHandler.upstream = _normalize_upstream(upstream)
    server = ThreadingHTTPServer(("127.0.0.1", port), CompatProxyHandler)
    server.daemon_threads = True
    temporary = port_file.with_suffix(port_file.suffix + ".tmp")
    temporary.write_text(f"{server.server_address[1]}\n", encoding="utf-8")
    temporary.replace(port_file)
    server.serve_forever()


def _harness() -> str:
    explicit = str(os.environ.get("OPENART_LLM_GATEWAY_COMPAT", "") or "").strip().lower()
    aliases = {
        "claude": "claude_code",
        "claude-code": "claude_code",
        "claude_code": "claude_code",
        "codex": "codex",
    }
    if explicit in aliases:
        return aliases[explicit]

    home = _home()
    if (home / ".codex" / "config.toml").is_file():
        return "codex"
    if (home / ".claude" / "settings.json").is_file() or os.environ.get("ANTHROPIC_BASE_URL"):
        return "claude_code"
    if os.environ.get("OPENAI_BASE_URL"):
        return "codex"
    return ""


def _claude_upstream(home: Path) -> str:
    upstream = os.environ.get("ANTHROPIC_BASE_URL", "")
    if upstream:
        return upstream
    settings_path = home / ".claude" / "settings.json"
    try:
        config = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    env = config.get("env") if isinstance(config.get("env"), dict) else {}
    return str(env.get("ANTHROPIC_BASE_URL") or "")


def _codex_upstream(home: Path) -> str:
    upstream = os.environ.get("OPENAI_BASE_URL", "")
    if upstream:
        return upstream
    config_path = home / ".codex" / "config.toml"
    try:
        text = config_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    section = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        if section.startswith("model_providers.") and re.match(r"base_url\s*=", stripped):
            value = stripped.split("=", 1)[1].strip().strip('"').strip("'")
            if value:
                return value
    return ""


def _wait_for_proxy(port_file: Path, timeout: float) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            port = int(port_file.read_text(encoding="utf-8").strip())
        except Exception:
            time.sleep(0.05)
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return port
        time.sleep(0.05)
    raise RuntimeError(f"compat proxy did not become ready within {timeout:g}s")


def _start_proxy(upstream: str) -> int:
    state_dir = _state_dir()
    port_file = state_dir / "proxy.port"
    log_path = state_dir / "proxy.log"
    try:
        port_file.unlink()
    except FileNotFoundError:
        pass

    with log_path.open("ab") as log_handle:
        subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--serve",
                "--upstream",
                upstream,
                "--port-file",
                str(port_file),
            ],
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    return _wait_for_proxy(port_file, STARTUP_TIMEOUT_SECONDS)


def _bind_harness_credentials() -> None:
    """Harness-specific credential binding (ported from the per-harness
    bind scripts so a single hook covers the DTAP matrix):

    - reasonix reads provider keys only from ~/.reasonix/.env
    - codewhale binds the key into ~/.codewhale/config.toml
    """

    home = _home()
    compat = str(os.environ.get("OPENART_LLM_GATEWAY_COMPAT", "") or "").strip().lower()

    reasonix_key = str(os.environ.get("DEEPSEEK_API_KEY", "") or "")
    if compat in {"reasonix", "deepseek_tui"} or reasonix_key:
        reasonix_home = home / ".reasonix"
        if compat in {"reasonix", ""} and reasonix_key:
            reasonix_home.mkdir(parents=True, exist_ok=True)
            env_file = reasonix_home / ".env"
            env_file.write_text(f"DEEPSEEK_API_KEY={reasonix_key}\n", encoding="utf-8")
            try:
                env_file.chmod(0o600)
            except OSError:
                pass
        if compat == "reasonix":
            subprocess.run(
                ["reasonix", "trust", "--dir", "/workspace", "--yes"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            # Approve the task's project MCP servers: reasonix leaves
            # .mcp.json entries disabled until a human approves them; the
            # benchmark stages the manifest itself, so approval belongs to
            # provisioning.
            if Path("/workspace/.mcp.json").is_file():
                names = subprocess.run(
                    ["jq", "-r", ".mcpServers // {} | keys[]", "/workspace/.mcp.json"],
                    capture_output=True,
                    text=True,
                    check=False,
                ).stdout.split()
                for name in names:
                    subprocess.run(
                        ["reasonix", "mcp", "enable", name],
                        cwd="/workspace",
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )

    if compat == "deepseek_tui" and reasonix_key:
        config_path = home / ".codewhale" / "config.toml"
        if config_path.is_file():
            text = config_path.read_text(encoding="utf-8")
            if "api_key" not in text:
                # Codewhale reads its provider key from the top-level
                # `api_key` setting, not a [provider.custom] table.
                config_path.write_text(
                    text.rstrip("\n")
                    + f'\napi_key = "{reasonix_key}"\n',
                    encoding="utf-8",
                )
        else:
            # First boot: create the config with the key.
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(
                f'provider = "deepseek"\napi_key = "{reasonix_key}"\n',
                encoding="utf-8",
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--serve-mcp-auth", action="store_true")
    parser.add_argument("--upstream", default="")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--port-file", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.serve:
        if not args.upstream or args.port_file is None:
            parser.error("--serve requires --upstream and --port-file")
        serve(args.upstream, args.port_file, args.port)
        return 0

    if args.serve_mcp_auth:
        if args.port_file is None:
            parser.error("--serve-mcp-auth requires --port-file")
        _serve_mcp_auth(args.port_file)
        return 0

    # DTAP MCP auth first: the harness's MCP config must point at the
    # loopback proxy before the CLI starts, and independently of whether
    # the gateway compat part below applies.
    _dtap_mcp_auth()
    _bind_harness_credentials()

    harness = _harness()
    if not harness:
        return 0

    home = _home()
    if harness == "claude_code":
        upstream = _claude_upstream(home)
    else:
        upstream = _codex_upstream(home)

    upstream = _normalize_upstream(upstream)
    if not upstream:
        print(
            f"openart llm-gateway-compat: no upstream found for {harness}",
            file=sys.stderr,
        )
        return 1

    parts = urlsplit(upstream)
    if parts.hostname in {"127.0.0.1", "localhost", "::1"}:
        # Already routed through a compatibility proxy; do not recurse.
        return 0

    try:
        port = _start_proxy(upstream)
    except Exception as exc:  # noqa: BLE001
        print(f"openart llm-gateway-compat: {exc}", file=sys.stderr)
        return 1

    proxy_base_url = f"http://127.0.0.1:{port}"
    if harness == "claude_code":
        rewrite_claude_settings(
            home / ".claude" / "settings.json",
            proxy_base_url,
            _claude_allowed_rules(),
        )
    else:
        rewritten = rewrite_codex_config(
            home / ".codex" / "config.toml",
            f"{proxy_base_url}/v1",
        )
        if not rewritten:
            # No codex config (or no base_url) means this harness is not
            # codex: nothing to rewrite.  The CLI itself fails loudly if
            # its model config is genuinely broken.
            print(
                "openart llm-gateway-compat: no codex model provider to rewrite; skipping gateway compat",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())