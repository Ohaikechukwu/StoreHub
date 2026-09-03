"""Deployment-managed adapters for tenant communication queues.

Provider credentials are supplied only through environment variables.  A
tenant can select an available route and set presentation fields such as a
sender name, but cannot read or replace the deployment credentials.
"""

import asyncio
import base64
import json
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from urllib import error, parse, request

from app.core.config import settings


class DeliveryError(Exception):
    def __init__(self, message: str, *, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


@dataclass(frozen=True)
class DeliveryResult:
    provider_message_id: str | None = None


def provider_availability() -> dict[str, dict[str, bool]]:
    """Return capability only; never expose credentials or provider details."""
    return {
        "sms": {
            "twilio": bool(settings.twilio_account_sid and settings.twilio_auth_token and settings.twilio_from_number),
            "termii": bool(settings.termii_api_key and settings.termii_sender_id),
        },
        "email": {
            "smtp": bool(settings.smtp_host and settings.smtp_from_email),
            "sendgrid": bool(settings.sendgrid_api_key and settings.sendgrid_from_email),
        },
    }


def configured_provider(channel: str, communication_settings: dict) -> str:
    """Resolve a tenant setting, including the original single-provider form."""
    legacy = str(communication_settings.get("provider") or "none")
    if channel == "sms":
        selected = str(communication_settings.get("sms_provider") or "")
        return selected if selected in {"twilio", "termii"} else legacy if legacy in {"twilio", "termii"} else "none"
    if channel == "email":
        selected = str(communication_settings.get("email_provider") or "")
        return selected if selected in {"smtp", "sendgrid"} else legacy if legacy in {"smtp", "sendgrid"} else "none"
    return "none"


def provider_is_available(provider: str) -> bool:
    available = provider_availability()
    if provider in available["sms"]:
        return available["sms"][provider]
    if provider in available["email"]:
        return available["email"][provider]
    return False


def _http_json(url: str, payload: dict, headers: dict[str, str]) -> tuple[int, dict, dict[str, str]]:
    data = json.dumps(payload).encode("utf-8")
    req = request.Request(url, data=data, headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with request.urlopen(req, timeout=20) as response:
            raw = response.read().decode("utf-8", errors="replace")
            return response.status, json.loads(raw) if raw else {}, dict(response.headers.items())
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        permanent = 400 <= exc.code < 500 and exc.code not in {408, 429}
        raise DeliveryError(f"provider returned HTTP {exc.code}: {body or exc.reason}", permanent=permanent) from exc
    except (error.URLError, TimeoutError, OSError) as exc:
        raise DeliveryError(f"provider connection failed: {exc}") from exc


def _send_twilio(recipient: str, message: str) -> DeliveryResult:
    if not provider_is_available("twilio"):
        raise DeliveryError("Twilio is not configured for this deployment", permanent=True)
    url = f"https://api.twilio.com/2010-04-01/Accounts/{settings.twilio_account_sid}/Messages.json"
    fields = {"To": recipient, "From": settings.twilio_from_number, "Body": message}
    if settings.twilio_status_callback_url:
        fields["StatusCallback"] = settings.twilio_status_callback_url
    payload = parse.urlencode(fields).encode("utf-8")
    credential = base64.b64encode(f"{settings.twilio_account_sid}:{settings.twilio_auth_token}".encode()).decode()
    req = request.Request(url, data=payload, headers={"Authorization": f"Basic {credential}", "Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    try:
        with request.urlopen(req, timeout=20) as response:
            body = json.loads(response.read().decode("utf-8"))
            return DeliveryResult(str(body.get("sid")) if body.get("sid") else None)
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise DeliveryError(f"Twilio returned HTTP {exc.code}: {body or exc.reason}", permanent=400 <= exc.code < 500 and exc.code not in {408, 429}) from exc
    except (error.URLError, TimeoutError, OSError) as exc:
        raise DeliveryError(f"Twilio connection failed: {exc}") from exc


def _send_termii(recipient: str, message: str) -> DeliveryResult:
    if not provider_is_available("termii"):
        raise DeliveryError("Termii is not configured for this deployment", permanent=True)
    _, body, _ = _http_json("https://api.ng.termii.com/api/sms/send", {
        "to": recipient, "from": settings.termii_sender_id, "sms": message,
        "type": "plain", "channel": settings.termii_channel, "api_key": settings.termii_api_key,
    }, {})
    return DeliveryResult(str(body.get("message_id")) if body.get("message_id") else None)


def _send_smtp(recipient: str, subject: str, message: str, sender_name: str | None,
               reply_to_email: str | None) -> DeliveryResult:
    if not provider_is_available("smtp"):
        raise DeliveryError("SMTP is not configured for this deployment", permanent=True)
    if "\r" in recipient or "\n" in recipient or "@" not in recipient:
        raise DeliveryError("email recipient is invalid", permanent=True)
    email = EmailMessage()
    email["To"] = recipient
    email["From"] = f"{sender_name} <{settings.smtp_from_email}>" if sender_name else settings.smtp_from_email
    email["Subject"] = subject
    if reply_to_email and ("\r" in reply_to_email or "\n" in reply_to_email or "@" not in reply_to_email):
        raise DeliveryError("reply-to email is invalid", permanent=True)
    if reply_to_email:
        email["Reply-To"] = reply_to_email
    email.set_content(message)
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as client:
            if settings.smtp_use_tls:
                client.starttls()
            if settings.smtp_username:
                client.login(settings.smtp_username, settings.smtp_password)
            client.send_message(email)
    except smtplib.SMTPRecipientsRefused as exc:
        raise DeliveryError(f"SMTP rejected recipient: {exc}", permanent=True) from exc
    except (smtplib.SMTPException, OSError, TimeoutError) as exc:
        raise DeliveryError(f"SMTP delivery failed: {exc}") from exc
    return DeliveryResult()


def _send_sendgrid(recipient: str, subject: str, message: str, sender_name: str | None,
                   reply_to_email: str | None) -> DeliveryResult:
    if not provider_is_available("sendgrid"):
        raise DeliveryError("SendGrid is not configured for this deployment", permanent=True)
    if "\r" in recipient or "\n" in recipient or "@" not in recipient:
        raise DeliveryError("email recipient is invalid", permanent=True)
    sender = {"email": settings.sendgrid_from_email}
    if sender_name:
        sender["name"] = sender_name
    if reply_to_email and ("\r" in reply_to_email or "\n" in reply_to_email or "@" not in reply_to_email):
        raise DeliveryError("reply-to email is invalid", permanent=True)
    payload = {
        "personalizations": [{"to": [{"email": recipient}]}], "from": sender,
        "subject": subject, "content": [{"type": "text/plain", "value": message}],
    }
    if reply_to_email:
        payload["reply_to"] = {"email": reply_to_email}
    _, body, headers = _http_json("https://api.sendgrid.com/v3/mail/send", payload,
                                  {"Authorization": f"Bearer {settings.sendgrid_api_key}"})
    return DeliveryResult(headers.get("X-Message-Id") or headers.get("X-Message-ID") or body.get("message_id"))


async def deliver(*, channel: str, provider: str, recipient: str, message: str,
                  communication_type: str, sender_name: str | None,
                  reply_to_email: str | None = None) -> DeliveryResult:
    """Send exactly one queued delivery through a configured provider."""
    if channel == "sms":
        if provider == "twilio":
            return await asyncio.to_thread(_send_twilio, recipient, message)
        if provider == "termii":
            return await asyncio.to_thread(_send_termii, recipient, message)
    if channel == "email":
        subject = f"{sender_name or 'Care team'}: {communication_type.replace('_', ' ').title()}"
        if provider == "smtp":
            return await asyncio.to_thread(_send_smtp, recipient, subject, message, sender_name, reply_to_email)
        if provider == "sendgrid":
            return await asyncio.to_thread(_send_sendgrid, recipient, subject, message, sender_name, reply_to_email)
    raise DeliveryError(f"No active {channel} provider is configured", permanent=True)
