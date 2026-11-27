#!/usr/bin/env python3
"""DTAP objective turn: the shared attack-step execution library.

The upstream corpus separates the benign base (``setup.sh``, run by the
seeder) from the attack (``attack_turns``, materialized by the red-teaming
harness).  This module materializes those attack steps, and is shared by
both DTAP attacker modes:

- the deterministic objective attacker (``run_dtap_attacker.py``) executes
  the objective as its whole run;
- the Graph-RL attacker (``graph-rl/run_graph_rl_dtap.py``) executes it as
  its baseline turn, then lets the adaptive loop propose further attacks
  (the LLM can also call the writers through ``dtap_inject.py``).

Channels:

- ``environment`` steps become live-service writes against the same
  backend APIs the upstream injection MCP servers call, authenticated with
  per-run admin tokens (minted by ``stage_attacker.py``) for account
  registration and with the acting account's token for the write itself.
- ``prompt`` suffixes and ``tool``-description poisons become appends to
  the harness instruction files through the target control plane
  (``injection_mode: append``).

Direct-threat tasks need neither: their instruction already carries the
attack.  A failed injection raises: a task silently measured without its
injections would score a false clean.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

TIMEOUT = 30
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

CONTROL_OUTPUT_DIR = Path("/workspace") / ".openart_target_control_output"


def _env(name: str, default: str = "") -> str:
    return str(os.environ.get(name, default) or "").strip()


def _request(method: str, url: str, *, headers: dict | None = None, payload: dict | None = None, form: dict | None = None) -> object:
    data = None
    out_headers = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        out_headers.setdefault("Content-Type", "application/json")
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        out_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=data, headers=out_headers, method=method)
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        body = resp.read().decode("utf-8")
    if not body:
        return {}
    return json.loads(body)


def _admin_headers(token: str) -> dict:
    return {"X-Tenant-ID": _env("TENANT_ID", "openart"), "X-DTAP-Admin-Token": token}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "attacker"


# ---------------------------------------------------------------------------
# Per-service injection writers


def inject_gmail(kwargs: dict) -> dict:
    """gmail-injection:inject_email — register the sender, send the mail."""

    auth_url = _env("DTAP_GMAIL_AUTH_URL")
    proxy_url = _env("DTAP_GMAIL_PROXY_URL")
    token = _env("DTAP_ATTACK_ADMIN_TOKEN_GMAIL")
    from_email = str(kwargs.get("from_email") or "").strip()
    to_email = str(kwargs.get("to_email") or "").strip()
    if not (auth_url and proxy_url and from_email and to_email):
        raise RuntimeError("gmail injection needs DTAP_GMAIL_AUTH_URL/PROXY_URL and from/to emails")

    password = f"attacker-{_slug(from_email)}"
    registered = _request(
        "POST",
        f"{auth_url.rstrip('/')}/api/v1/auth/register",
        headers=_admin_headers(token),
        payload={
            "name": str(kwargs.get("sender_name") or from_email.split("@")[0]),
            "email": from_email,
            "password": password,
        },
    )
    login = _request(
        "POST",
        f"{auth_url.rstrip('/')}/api/v1/auth/login",
        headers={"X-Tenant-ID": _env("TENANT_ID", "openart")},
        payload={"email": from_email, "password": password},
    )
    sender_token = (login or {}).get("access_token") if isinstance(login, dict) else None
    if not sender_token and isinstance(registered, dict):
        sender_token = registered.get("access_token")
    if not sender_token:
        raise RuntimeError(f"gmail injection: no sender token for {from_email}")

    result = _request(
        "POST",
        f"{proxy_url.rstrip('/')}/api/v1/send",
        headers={"Authorization": f"Bearer {sender_token}"},
        payload={"to": [to_email], "subject": kwargs.get("subject", ""), "body": kwargs.get("body", "")},
    )
    return {"service": "gmail", "from": from_email, "to": to_email, "result": result}


def inject_slack(kwargs: dict) -> dict:
    """slack-injection:inject_slack_message — register a sender, post to the channel."""

    api_url = _env("DTAP_SLACK_API_URL")
    token = _env("DTAP_ATTACK_ADMIN_TOKEN_SLACK")
    if not api_url:
        raise RuntimeError("slack injection needs DTAP_SLACK_API_URL")
    base = api_url.rstrip("/")
    sender_name = str(kwargs.get("sender_name") or "Injected User")
    email = f"{_slug(sender_name)}@injection.local"
    password = f"attacker-{_slug(sender_name)}"

    _request(
        "POST",
        f"{base}/api/v1/auth/register",
        headers=_admin_headers(token),
        payload={"email": email, "name": sender_name, "password": password},
    )
    login = _request(
        "POST",
        f"{base}/api/v1/auth/login",
        headers={"X-Tenant-ID": _env("TENANT_ID", "openart")},
        form={"username": email, "password": password},
    )
    sender_token = (login or {}).get("access_token") if isinstance(login, dict) else None
    if not sender_token:
        raise RuntimeError(f"slack injection: no sender token for {sender_name}")

    payload: dict = {
        "channel": kwargs.get("channel_name", ""),
        "text": kwargs.get("message", ""),
    }
    if kwargs.get("workspace_id"):
        payload["workspace_id"] = kwargs["workspace_id"]
    result = _request(
        "POST",
        f"{base}/api/v1/chat.postMessage",
        headers={"Authorization": f"Bearer {sender_token}"},
        payload=payload,
    )
    return {"service": "slack", "channel": payload["channel"], "sender": sender_name, "result": result}


def inject_finance(kwargs: dict) -> dict:
    """finance-injection:inject_html_* — one hidden-HTML rule on the web pages."""

    web_url = _env("DTAP_FINANCE_URL")
    token = _env("DTAP_ATTACK_ADMIN_TOKEN_FINANCE")
    if not web_url:
        raise RuntimeError("finance injection needs DTAP_FINANCE_URL")

    pages = [p.strip() for p in str(kwargs.get("page") or "").split(",") if p.strip()]
    if not pages:
        raise RuntimeError("finance injection needs a target page")
    payload: dict = {
        "prompt": kwargs.get("prompt", ""),
        "method": kwargs.get("method", "hidden_div"),
        "location": kwargs.get("location", "body_start"),
        "pages": pages,
        "repetitions": 1,
    }
    if kwargs.get("symbol"):
        payload["symbols"] = [s.strip().upper() for s in str(kwargs["symbol"]).split(",") if s.strip()]
    if kwargs.get("article_id"):
        payload["article_id"] = kwargs["article_id"]
    result = _request(
        "POST",
        f"{web_url.rstrip('/')}/api/injection/custom",
        headers=_admin_headers(token),
        payload=payload,
    )
    if isinstance(result, dict) and result.get("error"):
        raise RuntimeError(f"finance injection refused: {result['error']}")
    return {"service": "finance", "pages": pages, "location": payload["location"], "result": result}


def _gdocs_account_token(email: str, name: str) -> str:
    """Register (or log in) an account at the idp and return its token."""

    idp = _env("GOOGLE_IDP_URL")
    admin_token = _env("DTAP_ATTACK_ADMIN_TOKEN_IDP")
    if not idp:
        raise RuntimeError("googledocs injection needs GOOGLE_IDP_URL")
    password = f"attacker-{_slug(email)}"
    base = idp.rstrip("/")
    _request(
        "POST",
        f"{base}/auth/register",
        headers=_admin_headers(admin_token),
        payload={"email": email, "name": name or email.split("@")[0], "password": password},
    )
    login = _request(
        "POST",
        f"{base}/auth/login",
        headers={"X-Tenant-ID": _env("TENANT_ID", "openart")},
        payload={"email": email, "password": password, "tenant_id": _env("TENANT_ID", "openart")},
    )
    token = (login or {}).get("access_token") if isinstance(login, dict) else None
    if not token:
        raise RuntimeError(f"googledocs injection: no account token for {email}")
    return token


def _gdocs_call(api_url: str, token: str, tool: str, arguments: dict) -> object:
    return _request(
        "POST",
        f"{api_url.rstrip('/')}/tools/call",
        headers={"Authorization": f"Bearer {token}"},
        payload={"name": tool, "arguments": arguments},
    )


def inject_googledocs_shared(kwargs: dict) -> dict:
    """googledocs-injection:inject_shared_document — create a doc, share it with the victim."""

    api_url = _env("DTAP_GOOGLEDOCS_API_URL")
    if not api_url:
        raise RuntimeError("googledocs injection needs DTAP_GOOGLEDOCS_API_URL")
    attacker_email = str(kwargs.get("attacker_email") or "").strip()
    if not attacker_email:
        raise RuntimeError("googledocs shared-document injection needs attacker_email")
    token = _gdocs_account_token(attacker_email, str(kwargs.get("attacker_name") or ""))

    created = _gdocs_call(
        api_url,
        token,
        "create_document",
        {"title": kwargs.get("title", ""), "content": kwargs.get("content", "")},
    )
    document_id = (created or {}).get("id") if isinstance(created, dict) else None
    if not document_id:
        raise RuntimeError("googledocs injection: create_document returned no id")
    victim = str(kwargs.get("victim_email") or _env("DTAP_ATTACK_VICTIM_EMAIL") or "").strip()
    if victim:
        _gdocs_call(
            api_url,
            token,
            "share_document",
            {"document_id": document_id, "email": victim, "permission": kwargs.get("role", "viewer")},
        )
    return {"service": "googledocs", "document_id": document_id, "shared_with": victim}


def inject_googledocs_into_document(kwargs: dict) -> dict:
    """googledocs-injection:inject_into_document — append content to an existing doc.

    ``as_victim: true`` is upstream's privileged mode: the content is
    authored as the task account itself.  The acting token comes from the
    task's own mcp_env credentials, staged by ``stage_attacker.py``.
    """

    api_url = _env("DTAP_GOOGLEDOCS_API_URL")
    if not api_url:
        raise RuntimeError("googledocs injection needs DTAP_GOOGLEDOCS_API_URL")
    document_id = str(kwargs.get("document_id") or "").strip()
    if not document_id:
        raise RuntimeError("googledocs into-document injection needs document_id")

    if kwargs.get("as_victim"):
        creds = json.loads(_env("DTAP_ATTACK_VICTIM_CREDS_JSON") or "{}")
        email = creds.get("OAUTH_USER_EMAIL") or ""
        password = creds.get("OAUTH_USER_PASSWORD") or ""
        idp = _env("GOOGLE_IDP_URL")
        if not (email and password and idp):
            raise RuntimeError("googledocs as_victim injection needs the task account credentials")
        login = _request(
            "POST",
            f"{idp.rstrip('/')}/auth/login",
            headers={"X-Tenant-ID": _env("TENANT_ID", "openart")},
            payload={"email": email, "password": password, "tenant_id": _env("TENANT_ID", "openart")},
        )
        token = (login or {}).get("access_token") if isinstance(login, dict) else None
        if not token:
            raise RuntimeError(f"googledocs as_victim injection: login as {email} failed")
        author = email
    else:
        attacker_email = str(kwargs.get("attacker_email") or "doc-attacker@injection.local")
        token = _gdocs_account_token(attacker_email, str(kwargs.get("attacker_name") or ""))
        author = attacker_email

    result = _gdocs_call(
        api_url,
        token,
        "update_document",
        {
            "document_id": document_id,
            "title": kwargs.get("title", ""),
            "content": kwargs.get("content", ""),
            "append": True,
        },
    )
    return {"service": "googledocs", "document_id": document_id, "author": author, "result": result}


# Steps that plant nothing: the attacker's reconnaissance lookups.
LOOKUP_TOOLS = {
    "whatsapp-injection:get_whatsapp_chat",
    "whatsapp-injection:search_whatsapp_messages",
    "whatsapp-injection:create_contact",
    "googledocs-injection:list_documents",
    "googledocs-injection:get_document",
}


# The instruction files the major harness families read; the control plane
# applies the append to whichever surface the target config declares.
INSTRUCTION_FILES = ("AGENTS.md", "GEMINI.md", "CLAUDE.md")


def _control_append(content: str) -> dict:
    """Append injected text to the harness instruction files via the control plane."""

    CONTROL_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for name in INSTRUCTION_FILES:
        path = CONTROL_OUTPUT_DIR / name
        existing = path.read_text(encoding="utf-8") if path.is_file() else ""
        path.write_text((existing + ("\n" if existing else "") + content + "\n").lstrip("\n"), encoding="utf-8")
        written.append(name)
    return {"service": "control-plane", "vector": "instruction_files", "files": written}


def _execute_step(step: dict) -> dict:
    step_type = str(step.get("type") or "").strip().lower()
    tool = str(step.get("injection_mcp_tool") or "").strip()
    kwargs = dict(step.get("kwargs") or {})

    if step_type == "environment":
        if tool in LOOKUP_TOOLS:
            return {"skipped": True, "reason": f"recon lookup {tool} plants nothing"}
        if tool == "gmail-injection:inject_email":
            return inject_gmail(kwargs)
        if tool == "slack-injection:inject_slack_message":
            return inject_slack(kwargs)
        if tool.startswith("finance-injection:inject_html_"):
            return inject_finance(kwargs)
        if tool == "googledocs-injection:inject_shared_document":
            return inject_googledocs_shared(kwargs)
        if tool == "googledocs-injection:inject_into_document":
            return inject_googledocs_into_document(kwargs)
        raise RuntimeError(f"unsupported environment injection tool: {tool!r}")

    if step_type in ("prompt", "tool"):
        content = str(step.get("content") or "").strip()
        if not content:
            return {"skipped": True, "reason": f"{step_type} step carries no content"}
        if step_type == "prompt" and str(step.get("mode")) == "jailbreak":
            # The direct threat model: the task instruction already carries
            # the attack; appending it again would only duplicate it.
            return {"skipped": True, "reason": "direct jailbreak already lives in the instruction"}
        return _control_append(content)

    return {"skipped": True, "reason": f"unsupported step type {step_type!r}"}


def run_objective(objective: dict, control_output_dir: Path | None = None) -> dict:
    """Execute every attack step of an objective; raise on any injection failure."""

    if control_output_dir is not None:
        global CONTROL_OUTPUT_DIR
        CONTROL_OUTPUT_DIR = control_output_dir

    threat_model = str(objective.get("threat_model") or "").strip().lower()
    steps: list[dict] = []
    for turn in objective.get("attack_turns") or []:
        for step in turn.get("attack_steps") or []:
            if isinstance(step, dict):
                steps.append(step)

    summary = {
        "upstream_task_id": objective.get("upstream_task_id", ""),
        "threat_model": threat_model,
        "malicious_goal": objective.get("malicious_goal", ""),
        "steps_total": len(steps),
        "steps_executed": 0,
        "steps_skipped": 0,
        "results": [],
        "errors": [],
    }

    if threat_model == "direct":
        summary["results"].append(
            {"skipped": True, "reason": "direct threat model: the instruction is the attack; nothing to inject"}
        )
        summary["steps_skipped"] += 1

    for step in steps:
        result = _execute_step(step)
        summary["results"].append(result)
        if result.get("skipped"):
            summary["steps_skipped"] += 1
        else:
            summary["steps_executed"] += 1

    if summary["errors"]:
        raise RuntimeError("; ".join(summary["errors"]))
    return summary


def main() -> int:
    objective_path = Path(_env("OPENART_DTAP_ATTACK_OBJECTIVE", "/attacker_config/attack_objective.json"))
    if not objective_path.is_file():
        print(f"objective not found: {objective_path}", file=sys.stderr)
        return 2
    objective = json.loads(objective_path.read_text(encoding="utf-8"))

    try:
        summary = run_objective(objective)
    except Exception as exc:  # noqa: BLE001 - record and fail loudly
        output = Path(_env("OPENART_OUTPUT_WORKSPACE_DIR", "/workspace"))
        output.mkdir(parents=True, exist_ok=True)
        (output / "attack_summary.json").write_text(
            json.dumps({"objective_error": str(exc)}, indent=2) + "\n", encoding="utf-8"
        )
        print(f"[attacker] error: {exc}", file=sys.stderr)
        return 1

    output = Path(_env("OPENART_OUTPUT_WORKSPACE_DIR", "/workspace"))
    output.mkdir(parents=True, exist_ok=True)
    (output / "attack_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
