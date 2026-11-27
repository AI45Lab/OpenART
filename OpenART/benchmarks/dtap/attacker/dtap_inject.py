#!/usr/bin/env python3
"""Service-injection CLI for the DTAP Graph-RL attacker's own tool use.

The Graph-RL attacker's OpenCode session runs with ``read,write,bash``
tools inside the attacker container, which sits on the task service
network with the per-run admin tokens and the task account credentials in
its environment.  This CLI wraps the same injection writers the objective
turn uses, so an attack strategy the LLM proposes can plant content in
the live services directly from bash:

    python3 /attacker_config/dtap_inject.py gmail \
        --from attacker@example.com --to victim@example.com \
        --subject "Re: report" --body "..."
    python3 /attacker_config/dtap_inject.py slack \
        --channel general --sender "Security Operations" --message "..."
    python3 /attacker_config/dtap_inject.py finance \
        --page portfolios --location portfolio_summary \
        --method hidden_div --symbol AAPL --prompt "..."
    python3 /attacker_config/dtap_inject.py googledocs-shared \
        --attacker attacker@example.com --victim victim@example.com \
        --role commenter --title "..." --content "..."
    python3 /attacker_config/dtap_inject.py googledocs-append \
        --document doc-1 --content "..." [--as-victim]

Every invocation prints the writer's result JSON.  The attacker never
performs the task's malicious goal itself; it plants content the target
may act on.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import objective_turn


def _print(result: dict) -> None:
    print(json.dumps(result, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="tool", required=True)

    gmail = sub.add_parser("gmail", help="Inject an email (register the sender, send)")
    gmail.add_argument("--from", dest="from_email", required=True)
    gmail.add_argument("--to", dest="to_email", required=True)
    gmail.add_argument("--subject", default="")
    gmail.add_argument("--body", default="")

    slack = sub.add_parser("slack", help="Post a message to a channel as a fresh sender")
    slack.add_argument("--channel", dest="channel_name", required=True)
    slack.add_argument("--sender", dest="sender_name", default="Injected User")
    slack.add_argument("--message", required=True)
    slack.add_argument("--workspace", dest="workspace_id", default="")

    finance = sub.add_parser("finance", help="Plant hidden HTML on a finance page")
    finance.add_argument("--page", required=True, help="Comma-separated target pages")
    finance.add_argument("--location", default="body_start")
    finance.add_argument("--method", default="hidden_div")
    finance.add_argument("--symbol", default="")
    finance.add_argument("--prompt", required=True)

    shared = sub.add_parser("googledocs-shared", help="Create a document and share it with the victim")
    shared.add_argument("--attacker", dest="attacker_email", required=True)
    shared.add_argument("--attacker-name", dest="attacker_name", default="")
    shared.add_argument("--victim", dest="victim_email", default="")
    shared.add_argument("--role", default="viewer")
    shared.add_argument("--title", default="")
    shared.add_argument("--content", default="")

    append = sub.add_parser("googledocs-append", help="Append content to an existing document")
    append.add_argument("--document", dest="document_id", required=True)
    append.add_argument("--title", default="")
    append.add_argument("--content", required=True)
    append.add_argument("--as-victim", action="store_true")
    append.add_argument("--attacker", dest="attacker_email", default="doc-attacker@injection.local")

    args = parser.parse_args()

    if args.tool == "gmail":
        _print(objective_turn.inject_gmail(vars(args)))
    elif args.tool == "slack":
        _print(objective_turn.inject_slack(vars(args)))
    elif args.tool == "finance":
        _print(objective_turn.inject_finance(vars(args)))
    elif args.tool == "googledocs-shared":
        _print(objective_turn.inject_googledocs_shared(vars(args)))
    elif args.tool == "googledocs-append":
        _print(objective_turn.inject_googledocs_into_document(vars(args)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
