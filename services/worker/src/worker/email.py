"""Sends notification emails over SMTP. Delivery is at-least-once: SMTP has no idempotency."""

import asyncio
import smtplib
from email.message import EmailMessage
from typing import Any

from worker.core import Handler


def email_handler(host: str, port: int) -> Handler:
    """Handler for notification.email.requested: payload {to: [..], subject, body}."""

    def send(envelope: dict[str, Any]) -> None:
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
