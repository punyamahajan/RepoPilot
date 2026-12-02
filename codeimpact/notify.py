"""Outbound notification channels for alerts.

Persistent in-app notifications (the ``notifications`` table) are always on. Extra
channels implement ``NotificationChannel`` and are driven by ``dispatch_pending``,
which the single Watchdog worker calls each iteration. Every attempt is recorded in
``notification_deliveries`` with bounded retries, so delivery is durable across
restarts and nothing is reported as delivered unless the provider accepted it.

Implemented channel: ``WebhookChannel`` (generic JSON, or ntfy for phone push).
Web Push (VAPID) is NOT implemented; see ``webpush_status`` and the deployment docs.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Any, Protocol
from urllib.parse import urlsplit

import requests

from .operations import SEVERITIES, OperationalStore

MAX_ATTEMPTS = 5


class NotificationChannel(Protocol):
    name: str

    def send(self, notification: dict[str, Any]) -> None:
        """Deliver one notification or raise an exception describing the failure."""


class WebhookChannel:
    """POST alerts to a configured HTTPS endpoint.

    ``style="ntfy"`` sends the plain-text body with ntfy's Title/Priority/Tags headers,
    which the ntfy phone app shows as a push notification. ``style="json"`` sends a JSON
    document suitable for chat webhooks or automation.
    """

    def __init__(self, url: str, *, style: str = "json", min_severity: str = "medium",
                 token: str | None = None, timeout: float = 10.0):
        parts = urlsplit(url)
        host = parts.hostname or ""
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host == "localhost"
        if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
            raise ValueError("Alert webhooks must use https:// (plain http is allowed only for localhost).")
        if parts.username or parts.password:
            raise ValueError("Put webhook credentials in CODEIMPACT_ALERT_WEBHOOK_TOKEN, not in the URL.")
        if style not in {"json", "ntfy"}:
            raise ValueError("style must be 'json' or 'ntfy'.")
        if min_severity not in SEVERITIES:
            raise ValueError(f"min_severity must be one of: {', '.join(SEVERITIES)}.")
        self.url = url
        self.style = style
        self.min_rank = SEVERITIES.index(min_severity)
        self.token = token
        self.timeout = timeout
        self.name = f"webhook:{style}"

    def wants(self, notification: dict[str, Any]) -> bool:
        severity = notification.get("severity")
        return severity in SEVERITIES and SEVERITIES.index(severity) >= self.min_rank

    def send(self, notification: dict[str, Any]) -> None:
        headers = {"User-Agent": "CodeImpact-Alerts/1"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.style == "ntfy":
            priority = {"critical": "5", "high": "4", "medium": "3"}.get(notification["severity"], "2")
            headers.update({"Title": f"CodeImpact: {notification['title']}"[:250].encode("ascii", "replace").decode(),
                            "Priority": priority, "Tags": notification["severity"]})
            response = requests.post(self.url, data=notification["message"].encode("utf-8"),
                                     headers=headers, timeout=self.timeout, allow_redirects=False)
        else:
            response = requests.post(self.url, json={
                "source": "codeimpact", "id": notification["id"], "severity": notification["severity"],
                "title": notification["title"], "message": notification["message"],
                "created_at": notification["created_at"],
            }, headers=headers, timeout=self.timeout, allow_redirects=False)
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"Webhook answered HTTP {response.status_code}.")


def configured_channels() -> list[WebhookChannel]:
    url = os.getenv("CODEIMPACT_ALERT_WEBHOOK_URL", "").strip()
    if not url:
        return []
    return [WebhookChannel(
        url,
        style=os.getenv("CODEIMPACT_ALERT_WEBHOOK_STYLE", "json").strip().lower(),
        min_severity=os.getenv("CODEIMPACT_ALERT_MIN_SEVERITY", "medium").strip().lower(),
        token=os.getenv("CODEIMPACT_ALERT_WEBHOOK_TOKEN") or None,
    )]


def dispatch_pending(store: OperationalStore, channels: list, *, limit: int = 20) -> dict[str, dict[str, int]]:
    """Attempt delivery of undelivered broadcast notifications on every channel."""
    results: dict[str, dict[str, int]] = {}
    for channel in channels:
        counts = {"delivered": 0, "retrying": 0, "failed": 0, "skipped": 0}
        for item in store.pending_deliveries(channel.name, max_attempts=MAX_ATTEMPTS, limit=limit):
            if hasattr(channel, "wants") and not channel.wants(item):
                store.record_delivery(item["id"], channel.name, "skipped")
                counts["skipped"] += 1
                continue
            try:
                channel.send(item)
            except Exception as exc:
                final = item["delivery_attempts"] + 1 >= MAX_ATTEMPTS
                store.record_delivery(item["id"], channel.name, "failed" if final else "retrying", str(exc))
                counts["failed" if final else "retrying"] += 1
                continue
            store.record_delivery(item["id"], channel.name, "delivered")
            counts["delivered"] += 1
        results[channel.name] = counts
    return results


def channel_status(store: OperationalStore) -> dict[str, Any]:
    try:
        channels = configured_channels()
        error = None
    except ValueError as exc:
        channels, error = [], str(exc)
    return {
        "in_app": {"configured": True},
        "webhook": {
            "configured": bool(channels),
            "style": channels[0].style if channels else None,
            "error": error,
            "deliveries": store.delivery_summary(),
        },
        "web_push": webpush_status(),
    }


def webpush_status() -> dict[str, Any]:
    return {
        "configured": False,
        "implemented": False,
        "detail": "Browser Web Push (VAPID) is not implemented. Use the alert webhook with ntfy for phone push, "
                  "or see DEPLOYMENT.md for what Web Push would require.",
    }
