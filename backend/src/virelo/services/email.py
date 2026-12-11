# SPDX-License-Identifier: AGPL-3.0-or-later
"""Outbound email: SMTP (any provider, incl. Office 365 and Amazon SES SMTP), Resend, Brevo.

Every message is first written to `email_outbox`; a Temporal workflow delivers it with retries. With no
provider configured, messages stay in the outbox with status `not_configured`, visible to administrators,
so a fresh installation still works (sign-up is then by invitation or admin action).
"""

from __future__ import annotations

import asyncio
import ipaddress
import smtplib
import socket
import ssl
import unicodedata
import uuid
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from virelo.db.models import EmailOutbox
from virelo.egress.client import open_tunnel, proxy_address
from virelo.security.outbound import classify
from virelo.services.settings_store import get_setting

SETTING_KEY = "email"
PROVIDERS = ("smtp", "resend", "brevo", "ses_smtp")


class EmailNotConfigured(Exception):
    pass


def provider_configured(cfg: dict[str, Any]) -> bool:
    """Whether the installation can send email. While it can't, administrators see message bodies in the
    outbox (with their sign-in links) so they can pass them on by hand; once it can, they don't."""
    return cfg.get("provider") in PROVIDERS


SUBJECT_MAX = 300  # email_outbox.subject


def header_text(value: str, limit: int = SUBJECT_MAX) -> str:
    """A value that goes into an email header (subject, display name): control characters, line breaks
    included, become spaces, so text such as a workspace name can never start a new header (or make the
    message unsendable); runs of whitespace collapse; at most `limit` characters."""
    cleaned = "".join(" " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch for ch in value or "")
    cleaned = " ".join(cleaned.split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "…"


async def enqueue(session: AsyncSession, to: str, subject: str, body: str) -> uuid.UUID:
    row = EmailOutbox(to_address=header_text(to, 320), subject=header_text(subject), body_text=body)
    session.add(row)
    await session.flush()
    return row.id


def _smtp_socket(host: str, port: int, timeout: float) -> socket.socket:
    """Through the egress proxy when configured: resolve and check the mail server's address here (public or LAN,
    the same rule as every outbound URL), then tunnel to that address."""
    if proxy_address() is None:
        return socket.create_connection((host, port), timeout)
    try:
        ips = [str(ipaddress.ip_address(host.strip("[]")))]
    except ValueError:
        ips = list(
            dict.fromkeys(str(i[4][0]) for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        )
    if not ips or any(classify(ip) is None for ip in ips):
        raise OSError(f"the mail server {host} has an internal or reserved address")
    return open_tunnel(ips[0], port, timeout, checked=True)


class _SMTP(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):  # type: ignore[no-untyped-def]
        return _smtp_socket(host, port, timeout)


class _SMTPSSL(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):  # type: ignore[no-untyped-def]
        sock = _smtp_socket(host, port, timeout)
        return self.context.wrap_socket(sock, server_hostname=self._host)


def _smtp_send(cfg: dict[str, Any], secret: dict[str, Any], msg: EmailMessage) -> None:
    host, port = cfg["host"], int(cfg.get("port", 587))
    security = cfg.get("security", "starttls")  # starttls | ssl | none
    ctx = ssl.create_default_context()
    if security == "ssl":
        server: smtplib.SMTP = _SMTPSSL(host, port, timeout=30, context=ctx)
    else:
        server = _SMTP(host, port, timeout=30)
    try:
        server.ehlo()
        if security == "starttls":
            server.starttls(context=ctx)
            server.ehlo()
        if cfg.get("username"):
            server.login(cfg["username"], secret.get("password", ""))
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except smtplib.SMTPException:
            pass


def is_permanent(e: BaseException) -> bool:
    """A 5xx SMTP reply for every recipient (or a 4xx API rejection) will not succeed on retry."""
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return all(int(code) >= 500 for code, _msg in e.recipients.values())
    if isinstance(e, smtplib.SMTPResponseException):
        return e.smtp_code >= 500
    if isinstance(e, httpx.HTTPStatusError):
        return 400 <= e.response.status_code < 500 and e.response.status_code not in (408, 429)
    return False


async def deliver(cfg: dict[str, Any], secret: dict[str, Any], to: str, subject: str, body: str) -> str:
    """Send one message. Returns the provider name. Raises on failure."""
    provider = cfg.get("provider")
    if not provider_configured(cfg):
        raise EmailNotConfigured("no email provider configured")
    from_addr = cfg.get("from_address") or cfg.get("username")
    from_name = header_text(cfg.get("from_name", "Virelo"), 200)
    to, subject = header_text(to, 320), header_text(subject)
    if provider in ("smtp", "ses_smtp"):
        msg = EmailMessage()
        msg["From"] = formataddr((from_name, from_addr))
        msg["To"] = to
        msg["Subject"] = subject
        msg["Message-ID"] = make_msgid(domain=(from_addr or "virelo.local").split("@")[-1])
        msg.set_content(body)
        await asyncio.to_thread(_smtp_send, cfg, secret, msg)
    elif provider == "resend":
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {secret.get('api_key', '')}"},
                json={
                    "from": formataddr((from_name, from_addr)),
                    "to": [to],
                    "subject": subject,
                    "text": body,
                },
            )
            r.raise_for_status()
    elif provider == "brevo":
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(
                "https://api.brevo.com/v3/smtp/email",
                headers={"api-key": secret.get("api_key", ""), "accept": "application/json"},
                json={
                    "sender": {"name": from_name, "email": from_addr},
                    "to": [{"email": to}],
                    "subject": subject,
                    "textContent": body,
                },
            )
            r.raise_for_status()
    return provider


async def load_config(session: AsyncSession) -> tuple[dict[str, Any], dict[str, Any]]:
    return await get_setting(session, SETTING_KEY)
