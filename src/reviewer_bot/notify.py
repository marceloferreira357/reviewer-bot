"""Webhook notifications (Slack, Teams, Discord, Mattermost, or any JSON receiver).

The webhook URL is a secret, so it never sits in a config file: `[notify]
webhook_url_env` names the environment variable that holds it. Sending never
raises and never logs the URL."""

from __future__ import annotations

import json
import logging
import os
import urllib.request

log = logging.getLogger(__name__)

ICON = {"APPROVE": "✅", "REQUEST_CHANGES": "❌"}


def message(event: str, data: dict) -> str:
    pr = f"<{data.get('url', '')}|{data.get('repo', '')}#{data.get('number', '')}>"
    if event == "review_finished":
        verdict = data.get("verdict", "")
        word = "approved" if verdict == "APPROVE" else "requested changes on"
        dry = " (dry run, not posted)" if not data.get("posted", True) else ""
        n = len(data.get("blocking") or [])
        extra = f" · {n} blocking" if n else ""
        return f"{ICON.get(verdict, '•')} reviewer-bot {word} {pr}{extra}{dry}"
    if event == "review_failed":
        return f"⚠️ reviewer-bot couldn't review {pr}: {str(data.get('error', ''))[:200]}"
    if event == "held_for_ci":
        return f"⏳ reviewer-bot finished {pr}; it posts once CI is done"
    return f"reviewer-bot: {event} {pr}"


def send(cfg, event: str, data: dict) -> bool:
    n = cfg.notify
    if not n.webhook_url_env or event not in n.events:
        return False
    url = os.environ.get(n.webhook_url_env, "")
    if not url:
        log.debug("notify: $%s is not set; skipping", n.webhook_url_env)
        return False
    body = {"text": message(event, data)} if n.format == "slack" else {"event": event, **_jsonable(data)}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception as e:  # a notification must never break a review
        log.warning("notify: webhook failed (%s)", type(e).__name__)
        return False


def _jsonable(data: dict) -> dict:
    return json.loads(json.dumps(data, default=str))
