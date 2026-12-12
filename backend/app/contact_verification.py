import hashlib
import hmac
import logging
import os
import secrets
import smtplib
import ssl
import time
from datetime import timedelta
from email.message import EmailMessage
from email.utils import parseaddr

import httpx
from fastapi import HTTPException

from .db import MongoStore, as_utc, utcnow
from .models import ContactCode, User
from .security import limit_requests

CODE_LIFETIME = timedelta(minutes=10)
RESEND_INTERVAL = timedelta(minutes=1)
MAX_ATTEMPTS = 5
VERIFICATION_EMAIL_SUBJECT = "Your MediConnect verification code"
FAILED_DELIVERY_STATUSES = ("failed", "undelivered", "canceled")
RESEND_SETTINGS = ("RESEND_API_KEY", "OTP_EMAIL_FROM")
log = logging.getLogger(__name__)


def _secret() -> bytes:
    secret = os.getenv("OTP_SECRET", "").encode()
    if len(secret) < 32:
        raise HTTPException(503, "Code delivery is unavailable. Try again later.")
    return secret


def _digest(secret: bytes, value: str) -> str:
    return hmac.new(secret, value.encode(), hashlib.sha256).hexdigest()


def _code_digest(secret: bytes, user: User, nonce: str, code: str) -> str:
    return _digest(secret, f"otp:{user.id}:email:{user.email}:{nonce}:{code}")


def _delivery_payload(response: httpx.Response) -> dict:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _check_delivery_response(response: httpx.Response) -> None:
    response.raise_for_status()
    payload = _delivery_payload(response)
    if not isinstance(payload.get("id"), str) or not payload["id"].strip():
        raise HTTPException(503, "The delivery provider could not accept the code")
    if payload.get("status") in FAILED_DELIVERY_STATUSES:
        raise HTTPException(503, "The delivery provider could not accept the code")


def deliver_smtp_email(destination: str, message: str, *, subject: str, message_id: str | None) -> None:
    username = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    sender = os.getenv("OTP_EMAIL_FROM", "").strip() or username
    if not username or not password:
        raise HTTPException(503, "Email delivery is unavailable. Configure the SMTP account.")
    try:
        port = int(os.getenv("SMTP_PORT", "587"))
        if port not in {465, 587}:
            raise ValueError("Unsupported secure SMTP port")
        email = EmailMessage()
        email["From"] = sender
        email["To"] = destination
        email["Subject"] = subject
        if message_id:
            email["Message-ID"] = message_id
        email.set_content(message)
        host = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
        context = ssl.create_default_context()
        if port == 465:
            connection = smtplib.SMTP_SSL(host, port, timeout=8, context=context)
        else:
            connection = smtplib.SMTP(host, port, timeout=8)
        with connection as smtp:
            smtp.ehlo()
            if port == 587:
                smtp.starttls(context=context)
                smtp.ehlo()
            smtp.login(username, password)
            if smtp.send_message(email):
                raise HTTPException(503, "The email provider rejected the recipient.")
    except (smtplib.SMTPException, OSError, ValueError):
        raise HTTPException(503, "The email provider could not accept the message.") from None


def email_provider() -> str:
    # Render Free blocks SMTP, including when a local .env was imported.
    if os.getenv("RENDER") == "true":
        return "resend"
    return os.getenv("OTP_EMAIL_PROVIDER", "resend").strip().lower()


def email_configured() -> bool:
    if email_provider() == "smtp":
        return all(os.getenv(name, "").strip() for name in ("SMTP_USERNAME", "SMTP_PASSWORD"))
    return email_provider() == "resend" and all(os.getenv(name, "").strip() for name in RESEND_SETTINGS)


def check_otp_configuration() -> None:
    if len(os.getenv("OTP_SECRET", "").encode()) < 32:
        log.warning("OTP delivery requires OTP_SECRET with at least 32 bytes.")
    if email_provider() != "resend":
        return
    missing = [name for name in RESEND_SETTINGS if not os.getenv(name, "").strip()]
    if missing:
        log.warning("Resend email delivery is missing %s.", ", ".join(missing))
    else:
        sender = parseaddr(os.environ["OTP_EMAIL_FROM"])[1].lower()
        if "@" not in sender or sender.endswith(("@gmail.com", "@resend.dev")):
            log.warning("Set OTP_EMAIL_FROM to an address on your verified Resend domain for production delivery.")


def _send_resend(payload: dict, idempotency_key: str | None) -> None:
    # Queued notifications supply their own key and handle retries in the worker.
    # For OTPs, retry a lost response once without sending a duplicate email.
    headers = {"Authorization": f"Bearer {os.environ['RESEND_API_KEY'].strip()}",
               "Idempotency-Key": idempotency_key or secrets.token_hex(16)}
    attempts = 1 if idempotency_key else 2
    for attempt in range(attempts):
        try:
            response = httpx.post("https://api.resend.com/emails", headers=headers, json=payload, timeout=8)
            _check_delivery_response(response)
            return
        except httpx.HTTPStatusError as exc:
            if attempt + 1 == attempts or exc.response.status_code not in (500, 502, 503, 504):
                raise
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
            if attempt + 1 == attempts:
                raise
        time.sleep(0.5)


def deliver_email(destination: str, subject: str, message: str, *, idempotency_key: str | None = None) -> None:
    provider = email_provider()
    if provider == "smtp":
        message_id = f"<{idempotency_key}@mediconnect.local>" if idempotency_key else None
        deliver_smtp_email(destination, message, subject=subject, message_id=message_id)
        return
    if provider == "resend" and email_configured():
        _send_resend({"from": os.environ["OTP_EMAIL_FROM"].strip(), "to": [destination],
                      "subject": subject, "text": message}, idempotency_key)
        return
    raise HTTPException(503, "Email delivery provider is not configured.")


def deliver_code(destination: str, code: str) -> None:
    message = f"Your MediConnect verification code is {code}. It expires in 10 minutes. Do not share this code."
    deliver_email(destination, VERIFICATION_EMAIL_SUBJECT, message)


def contact_status(user: User) -> dict:
    challenge = user.email_code
    now = utcnow()
    active = challenge and challenge["attempts"] < MAX_ATTEMPTS and as_utc(challenge["expires_at"]) > now
    return {"verified": user.email_verified_at is not None,
            "expires_at": as_utc(challenge["expires_at"]) if active else None,
            "resend_at": as_utc(challenge["sent_at"]) + RESEND_INTERVAL if challenge else None}


def send_code(db: MongoStore, user: User, source: str) -> User:
    if user.email_verified_at:
        return user
    secret = _secret()
    now = utcnow()
    previous = user.email_code
    if previous and as_utc(previous["sent_at"]) + RESEND_INTERVAL > now:
        raise HTTPException(429, "Wait one minute before requesting another code.")
    limit_requests(db, "otp-source", _digest(secret, source), limit=30, seconds=3600)
    limit_requests(db, "otp-account-email", str(user.id), limit=5, seconds=3600)
    limit_requests(db, "otp-recipient-email", _digest(secret, user.email.casefold()), limit=5, seconds=3600)
    code = f"{secrets.randbelow(1_000_000):06d}"
    nonce = secrets.token_hex(16)
    challenge: ContactCode = {"nonce": nonce, "digest": _code_digest(secret, user, nonce, code),
                              "attempts": 0, "sent_at": now, "expires_at": now + CODE_LIFETIME}
    previous_version = {"email_code.nonce": previous["nonce"]} if previous else {"email_code": None}
    updated = db.update(User, {"_id": user.id, "email": user.email, "email_verified_at": None, **previous_version},
                        {"email_code": challenge})
    if not updated:
        raise HTTPException(409, "Verification has changed. Refresh the page and try again.")
    try:
        deliver_code(user.email, code)
    except (httpx.HTTPError, HTTPException) as exc:
        db.update(User, {"_id": user.id, "email_code.nonce": nonce}, {"email_code": None})
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        log.warning("Verification email delivery failed (%s, HTTP %s)", type(exc).__name__, status)
        raise HTTPException(503, "Could not send the code. Check your email address and try again.") from None
    return updated


def check_code(db: MongoStore, user: User, code: str) -> User:
    if user.email_verified_at:
        return user
    challenge = user.email_code
    if not challenge or as_utc(challenge["expires_at"]) <= utcnow():
        raise HTTPException(400, "This code has expired. Request a new code.")
    secret = _secret()
    nonce = challenge["nonce"]
    active = {"_id": user.id, "email": user.email, "email_verified_at": None,
              "email_code.nonce": nonce, "email_code.expires_at": {"$gt": utcnow()}}
    attempt = db.update(User, {**active, "email_code.attempts": {"$lt": MAX_ATTEMPTS}}, {},
                        increments={"email_code.attempts": 1})
    if not attempt:
        raise HTTPException(429, "This code is no longer usable. Request a new code.")
    if not hmac.compare_digest(_code_digest(secret, user, nonce, code), challenge["digest"]):
        if attempt.email_code["attempts"] >= MAX_ATTEMPTS:
            raise HTTPException(429, "Too many incorrect codes. Request a new code.")
        raise HTTPException(400, "That code is incorrect. Check the message and try again.")
    now = utcnow()
    confirmed = db.update(User, {**active, "email_code.expires_at": {"$gt": now}},
                          {"email_verified_at": now, "email_code": None})
    if not confirmed:
        raise HTTPException(409, "Verification has changed. Refresh the page and try again.")
    return confirmed
