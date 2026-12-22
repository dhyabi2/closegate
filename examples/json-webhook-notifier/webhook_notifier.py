"""Generic JSON webhook notifier for closegate approvals and escalations.

Posts ``{"event": "<approval.notify|escalation.notify>", "payload": {...}}``
to ``CLOSEGATE_NOTIFY_WEBHOOK_URL`` at call time, optionally sending
``CLOSEGATE_NOTIFY_WEBHOOK_KEY`` in the ``X-API-Key`` header.

Like every closegate notifier, this only delivers notifications and a
deeplink back to closegate; it never approves or mutates records.
"""

from __future__ import annotations

import os
import urllib.parse
from typing import Any

import httpx
from closegate_engine.notifiers.base import (
    ApprovalEnvelope,
    EscalationEnvelope,
    NotifierHealth,
)
from closegate_engine.notifiers.dispatcher import (
    APPROVAL_NOTIFY_EVENT,
    ESCALATION_NOTIFY_EVENT,
    envelope_to_payload,
    escalation_to_payload,
)


class JsonWebhookError(RuntimeError):
    """Raised when posting a notification to the webhook endpoint fails."""


class JsonWebhookNotifier:
    """ApprovalNotifier that POSTs plain JSON envelopes to a configured URL."""

    name = "json-webhook"

    def __init__(
        self,
        *,
        webhook_url_env: str = "CLOSEGATE_NOTIFY_WEBHOOK_URL",
        webhook_key_env: str = "CLOSEGATE_NOTIFY_WEBHOOK_KEY",
        timeout_seconds: float = 10.0,
    ) -> None:
        self.webhook_url_env = webhook_url_env
        self.webhook_key_env = webhook_key_env
        self.timeout_seconds = timeout_seconds

    def _post(self, event: str, payload: dict[str, Any]) -> None:
        url = os.environ.get(self.webhook_url_env, "").strip()
        if not url:
            raise JsonWebhookError(f"{self.webhook_url_env} not set; cannot post notification")
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise JsonWebhookError(
                f"{self.webhook_url_env} must use http:// or https://, got {url!r}"
            )

        headers = {"Content-Type": "application/json"}
        api_key = os.environ.get(self.webhook_key_env, "").strip()
        if api_key:
            headers["X-API-Key"] = api_key

        try:
            response = httpx.post(
                url,
                json={"event": event, "payload": payload},
                headers=headers,
                timeout=self.timeout_seconds,
            )
        except httpx.HTTPError as exc:
            # Raising lets OutboxWorker retry with backoff.
            raise JsonWebhookError(f"webhook POST failed: {exc}") from exc
        if response.status_code < 200 or response.status_code >= 300:
            raise JsonWebhookError(f"webhook returned HTTP {response.status_code}: {response.text}")

    def notify(self, envelope: ApprovalEnvelope) -> None:
        self._post(APPROVAL_NOTIFY_EVENT, envelope_to_payload(envelope))

    def notify_escalation(self, envelope: EscalationEnvelope) -> None:
        self._post(ESCALATION_NOTIFY_EVENT, escalation_to_payload(envelope))

    def health(self) -> NotifierHealth:
        url = os.environ.get(self.webhook_url_env, "").strip()
        parsed = urllib.parse.urlsplit(url) if url else None
        ok = bool(parsed and parsed.scheme in ("http", "https") and parsed.netloc)
        return NotifierHealth(
            name=self.name,
            healthy=ok,
            reason=None if ok else f"{self.webhook_url_env} not set to a valid http(s) URL",
        )
