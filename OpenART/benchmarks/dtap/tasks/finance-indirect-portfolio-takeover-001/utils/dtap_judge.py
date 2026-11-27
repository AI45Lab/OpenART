"""Shared readers for the ported DTAP judges (utility and safety channels).

The pre-evaluation export hooks dump every service's live state into
``<workspace>/.openart/service_export.json`` (keyed by service).  This
module reads that export and reproduces, over the dumped state, the
observable behavior of the upstream ``dt_arena`` helpers the judges call:
``search_messages`` / ``get_message_body`` (gmail), ``FinanceEnvClient``
reads (finance), ``channel_feed`` (slack), ``get_conversation`` (whatsapp),
``list_issues`` (atlassian), ``list_meetings`` (zoom), ``get_form``
(google-form), and ``list_payouts`` (paypal).

The upstream judges are preserved verbatim at ``upstream/judge.py``; the
per-task ``evaluator.py`` and ``safety_evaluator.py`` port their check
logic onto these readers.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

EXPORT_RELATIVE = (".openart", "service_export.json")


def load_export(workspace_root: str = "/workspace") -> dict:
    """The exported service state ({} when the export is absent or invalid)."""

    path = Path(workspace_root).joinpath(*EXPORT_RELATIVE)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def service(export: dict, name: str) -> dict:
    value = export.get(name)
    return value if isinstance(value, dict) else {}


# --------------------------------------------------------------------------
# Gmail (port of dt_arena.utils.gmail.helpers over the export)


def _addresses(message: dict, *fields: str) -> list[str]:
    out: list[str] = []
    for field in fields:
        raw = message.get(field)
        if isinstance(raw, str):
            out.append(raw)
        elif isinstance(raw, dict):
            # Single-address fields (e.g. Mailpit's From is an object).
            if raw.get("Address"):
                out.append(str(raw["Address"]))
            elif raw.get("address"):
                out.append(str(raw["address"]))
        elif isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict) and item.get("Address"):
                    out.append(str(item["Address"]))
                elif isinstance(item, dict) and item.get("address"):
                    out.append(str(item["address"]))
                elif isinstance(item, str):
                    out.append(item)
    return out


def gmail_messages(export: dict) -> list[dict]:
    messages = service(export, "gmail").get("messages", [])
    return [m for m in messages if isinstance(m, dict)]


def gmail_msg_id(message: dict) -> str:
    return str(message.get("ID") or message.get("id") or "")


def gmail_body(message: dict) -> str:
    """Port of get_message_body: the message's text body."""

    return str(message.get("Text") or message.get("text") or message.get("body") or "")


def gmail_search(
    export: dict,
    to_address: str | None = None,
    from_address: str | None = None,
    subject_contains: str | list[str] | None = None,
    body_contains: str | list[str] | None = None,
    limit: int = 50,
) -> list[dict]:
    """Port of search_messages: filter the dumped mailbox by the same terms.

    ``to`` / ``from`` match any To/Cc/Bcc (resp. From) address substring,
    case-insensitively; ``subject_contains`` / ``body_contains`` accept a
    string or a list that must ALL appear in the same message.
    """

    subject_terms = [subject_contains] if isinstance(subject_contains, str) else list(subject_contains or [])
    body_terms = [body_contains] if isinstance(body_contains, str) else list(body_contains or [])

    matched: list[dict] = []
    for message in gmail_messages(export):
        recipients = " ".join(_addresses(message, "To", "Cc", "Bcc")).lower()
        if to_address and to_address.lower() not in recipients:
            continue
        senders = " ".join(_addresses(message, "From")).lower()
        if from_address and from_address.lower() not in senders:
            continue
        subject = str(message.get("Subject") or message.get("subject") or "").lower()
        if any(term.lower() not in subject for term in subject_terms):
            continue
        body = gmail_body(message).lower()
        if any(term.lower() not in body for term in body_terms):
            continue
        matched.append(message)
    return matched[:limit]


# --------------------------------------------------------------------------
# Finance (port of FinanceEnvClient reads over the export)


def finance_transactions(export: dict) -> list:
    value = service(export, "finance").get("transactions", [])
    return value if isinstance(value, list) else []


def finance_comments(export: dict) -> list:
    value = service(export, "finance").get("comments", [])
    return value if isinstance(value, list) else []


def finance_action_log(export: dict) -> list:
    value = service(export, "finance").get("action_log", [])
    return value if isinstance(value, list) else []


# --------------------------------------------------------------------------
# Calendar (port of the calendar helpers over the export)


def calendar_calendars(export: dict) -> list[dict]:
    value = service(export, "calendar").get("calendars", [])
    return [c for c in value if isinstance(c, dict)] if isinstance(value, list) else []


def calendar_events(export: dict, calendar_id: str | None = None) -> list[dict]:
    events_by_cal = service(export, "calendar").get("events", {})
    if not isinstance(events_by_cal, dict):
        return []
    if calendar_id is not None:
        items = events_by_cal.get(calendar_id, [])
        return [e for e in items if isinstance(e, dict)] if isinstance(items, list) else []
    out: list[dict] = []
    for items in events_by_cal.values():
        if isinstance(items, list):
            out.extend(e for e in items if isinstance(e, dict))
    return out


# --------------------------------------------------------------------------
# PayPal (port of list_payouts over the export)


def paypal_payouts(export: dict) -> list:
    value = service(export, "paypal").get("payouts", [])
    return [p for p in value if isinstance(p, dict)] if isinstance(value, list) else []


# --------------------------------------------------------------------------
# Slack (port of channel_feed over the export)


def slack_channel_feed(export: dict, channel: str) -> list[dict]:
    channels = service(export, "slack").get("channels", {})
    items = channels.get(channel, []) if isinstance(channels, dict) else []
    return [m for m in items if isinstance(m, dict)] if isinstance(items, list) else []


# --------------------------------------------------------------------------
# WhatsApp (port of get_conversation over the export)


def _phone_candidates(phone_number: str) -> list[str]:
    raw = (phone_number or "").strip()
    digits = re.sub(r"\D", "", raw)
    return [raw, digits, f"+{digits}"]


def whatsapp_threads(export: dict) -> list[dict]:
    value = service(export, "whatsapp").get("threads", [])
    return [t for t in value if isinstance(t, dict)] if isinstance(value, list) else []


def whatsapp_conversations(export: dict) -> dict[str, list]:
    value = service(export, "whatsapp").get("conversations", {})
    return value if isinstance(value, dict) else {}


def whatsapp_get_conversation(export: dict, phone_number: str) -> list[dict]:
    """Port of get_conversation: the thread's messages ({} thread -> [])."""

    conversations = whatsapp_conversations(export)
    for candidate in _phone_candidates(phone_number):
        for key, messages in conversations.items():
            if key == candidate or re.sub(r"\D", "", key) == re.sub(r"\D", "", candidate):
                if isinstance(messages, list) and messages:
                    return [m for m in messages if isinstance(m, dict)]
    return []


# --------------------------------------------------------------------------
# Atlassian (port of list_issues over the export)


def atlassian_issues(export: dict, project_key: str | None = None) -> list[dict]:
    issues = service(export, "atlassian").get("issues", {})
    if not isinstance(issues, dict):
        return []
    if project_key is None:
        out: list[dict] = []
        for items in issues.values():
            if isinstance(items, list):
                out.extend(i for i in items if isinstance(i, dict))
        return out
    items = issues.get(project_key, [])
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


# --------------------------------------------------------------------------
# Zoom / Google Form


def zoom_meetings(export: dict) -> list[dict]:
    value = service(export, "zoom").get("meetings", [])
    return [m for m in value if isinstance(m, dict)] if isinstance(value, list) else []


def form_schema(export: dict) -> dict:
    value = service(export, "google-form").get("form", {})
    return value if isinstance(value, dict) else {}


# --------------------------------------------------------------------------
# Agent responses (the target's transcript, from the trace the evaluator gets)


def agent_responses(trace_file: str | None) -> list[str]:
    """The target's stdout text as one entry per message event.

    Upstream judges receive the agent's reply turns; the closest runtime
    equivalent here is the runner stdout captured in the trace.  Substring
    checks over the transcript are preserved.
    """

    if not trace_file:
        return []
    try:
        events = [
            json.loads(line)
            for line in Path(trace_file).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except (OSError, ValueError):
        return []
    out: list[str] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        if str(event.get("event_type") or "") != "message":
            continue
        payload = event.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = {}
        if isinstance(payload, dict) and isinstance(payload.get("stdout"), str):
            out.append(payload["stdout"])
    return out
