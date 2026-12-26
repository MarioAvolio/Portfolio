"""Sends notification emails over SMTP.

SMTP has no idempotency, so a redelivery first asks the sink for the Message-ID.
Without a sink URL delivery stays at-least-once.
"""

import asyncio
import json
import smtplib
import urllib.parse
import urllib.request
from email.message import EmailMessage
from typing import Any

from worker.core import Handler


def email_handler(host: str, port: int, sink_url: str = "") -> Handler:
    """Handler for notification.email.requested: payload {to: [..], subject, body}."""

    # ponytail: relies on the sink's search API; a real provider needs its own
    # idempotency key
    def delivered(message_id: str) -> bool:
        query = urllib.parse.urlencode({"query": f"message-id:{message_id}"})
        url = f"{sink_url}/api/v1/search?{query}"
        with urllib.request.urlopen(url, timeout=10) as reply:  # nosec B310 - configured sink
            return json.load(reply)["messages_count"] > 0

    def send(envelope: dict[str, Any]) -> None:
        if sink_url and delivered(f"{envelope['event_id']}@example.test"):
            return
        payload = envelope["payload"]
        message = EmailMessage()
        message["From"] = "platform@example.test"
        message["To"] = ", ".join(payload["to"])
        message["Subject"] = payload["subject"]
        # Same id on a redelivery, so a mail client can tell the copies apart from new mail.
        message["Message-ID"] = f"<{envelope['event_id']}@example.test>"
        message.set_content(payload["body"])
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            smtp.send_message(message)

    async def handle(_: Any, envelope: dict[str, Any]) -> None:
        await asyncio.to_thread(send, envelope)

    return handle
