"""Emails for ``AskDianaClient.notify(email=True)``, sent through the
extension's own SMTP server.

Ask DIANA doesn't send extension emails. It checks the recipients and returns
their addresses and the text; this module sends them from your server, so
they come from your address and your provider's limits apply.

Settings, from the extension's environment (or pass ``SmtpSettings`` to
``notify(..., smtp=...)``)::

    SMTP_HOST=smtp.example.com
    SMTP_PORT=587                  # optional, default 587 (465 for ssl)
    SMTP_USER=notifications@example.com
    SMTP_PASSWORD=...
    SMTP_FROM=notifications@example.com   # optional, default SMTP_USER
    SMTP_FROM_NAME=Social Post Drafter    # optional, default the extension name
    SMTP_SECURITY=starttls         # starttls (default), ssl, or none (local test servers only)
"""

import logging
import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from html import escape
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SECURITY_MODES = ("starttls", "ssl", "none")


class SmtpNotConfigured(ValueError):
    """``notify(email=True)`` was called without SMTP settings."""


@dataclass
class SmtpSettings:
    host: str
    user: str
    password: str
    port: Optional[int] = None
    from_address: Optional[str] = None
    from_name: Optional[str] = None
    security: str = "starttls"
    timeout: int = 20

    def __post_init__(self):
        self.security = (self.security or "starttls").strip().lower()
        if self.security not in SECURITY_MODES:
            raise SmtpNotConfigured(f"SMTP_SECURITY must be one of {', '.join(SECURITY_MODES)}")
        if not self.host or not self.user or not self.password:
            raise SmtpNotConfigured(
                "Set SMTP_HOST, SMTP_USER and SMTP_PASSWORD to send emails: "
                "Ask DIANA sends extension emails only through your own SMTP server"
            )
        if not self.port:
            self.port = 465 if self.security == "ssl" else 587

    @classmethod
    def from_env(cls, environ=None) -> "SmtpSettings":
        env = os.environ if environ is None else environ
        port = (env.get("SMTP_PORT") or "").strip()
        try:
            port_number = int(port) if port else None
        except ValueError:
            raise SmtpNotConfigured("SMTP_PORT must be a number") from None
        return cls(
            host=(env.get("SMTP_HOST") or "").strip(),
            user=(env.get("SMTP_USER") or "").strip(),
            password=env.get("SMTP_PASSWORD") or "",
            port=port_number,
            from_address=(env.get("SMTP_FROM") or "").strip() or None,
            from_name=(env.get("SMTP_FROM_NAME") or "").strip() or None,
            security=env.get("SMTP_SECURITY") or "starttls",
        )

    def connect(self) -> smtplib.SMTP:
        if self.security == "ssl":
            return smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout,
                                    context=ssl.create_default_context())
        server = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
        if self.security == "starttls":
            server.starttls(context=ssl.create_default_context())
        return server


def build_message(settings: SmtpSettings, to: str, email: Dict[str, Any]) -> EmailMessage:
    """One email for one recipient, from the details Ask DIANA returned."""
    name = email.get("extension_name") or ""
    title = " ".join(str(email.get("title") or "").split())
    text = str(email.get("message") or "")
    url = str(email.get("open_url") or "")
    sender = settings.from_address or settings.user

    msg = EmailMessage()
    msg["From"] = formataddr((settings.from_name or name, sender))
    msg["To"] = to
    msg["Subject"] = " ".join(str(email.get("subject") or title).split())
    msg["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2] or None)
    msg.set_content("\n\n".join(part for part in (title, text, f"Open in Ask DIANA: {url}") if part))
    body = f"<p>{escape(text)}</p>" if text else ""
    msg.add_alternative(f"""\
<p style="color:#666;font-size:12px;">From the {escape(name)} extension in Ask DIANA</p>
<h2 style="color:#1a1a2e;">{escape(title)}</h2>
{body}
<p><a href="{escape(url)}" style="display:inline-block;padding:10px 18px;background:#1a1a2e;color:#fff;text-decoration:none;border-radius:6px;">Open in Ask DIANA</a></p>
""", subtype="html")
    return msg


def send_emails(settings: SmtpSettings, email: Dict[str, Any]) -> Tuple[int, List[str], Optional[str]]:
    """Send one email to each address in ``email["to"]``, over one connection.

    Returns ``(sent, failed_addresses, error)``; never raises, because the
    bell notifications have already been created by then."""
    to = list(email.get("to") or [])
    if not to:
        return 0, [], None
    try:
        server = settings.connect()
    except (OSError, smtplib.SMTPException) as exc:
        logger.warning("notify: can't connect to SMTP server %s:%s: %s", settings.host, settings.port, exc)
        return 0, to, f"Can't connect to the SMTP server: {exc}"
    sent, failed, error = 0, [], None
    waiting = list(to)
    try:
        server.login(settings.user, settings.password)
        while waiting:
            address = waiting[0]
            try:
                server.send_message(build_message(settings, address, email))
                sent += 1
            except smtplib.SMTPServerDisconnected:
                raise
            except smtplib.SMTPException as exc:  # this address was refused; try the others
                logger.warning("notify: email to %s failed: %s", address, exc)
                failed.append(address)
                error = f"SMTP error: {exc}"
            waiting.pop(0)
    except (OSError, smtplib.SMTPException) as exc:  # login failed or the connection dropped
        logger.warning("notify: SMTP failed: %s", exc)
        failed += waiting
        error = f"SMTP error: {exc}"
    finally:
        try:
            server.quit()
        except Exception:
            pass
    return sent, failed, error
