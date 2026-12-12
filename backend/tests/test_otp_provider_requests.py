import json
import re
import smtplib
from datetime import timedelta
from unittest.mock import MagicMock

import httpx
import mongomock
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import contact_verification as otp
from app.contact_verification import deliver_code, deliver_email
from app.db import MongoStore, ensure_indexes, get_store, utcnow
from app.main import app
from app.models import GuestChallenge, User
from app.security import hash_password


@pytest.fixture
def resend_config(monkeypatch):
    monkeypatch.setenv("OTP_EMAIL_PROVIDER", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "re_fictional_test")
    monkeypatch.setenv("OTP_EMAIL_FROM", "MediConnect <accounts@example.com>")


def test_render_uses_resend_even_with_local_smtp_settings(monkeypatch, resend_config, smtp_account):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("OTP_EMAIL_FROM", "MediConnect <accounts@example.com>")
    factory, _ = smtp_account
    def handle(request):
        assert request.method == "POST"
        assert request.url.host == "api.resend.com"
        assert request.url.path == "/emails"
        assert request.headers["Authorization"] == "Bearer re_fictional_test"
        body = json.loads(request.content)
        assert body["from"] == "MediConnect <accounts@example.com>"
        assert body["to"] == ["patient@example.com"]
        assert "381256" in body["text"]
        return httpx.Response(200, json={"id": "sandbox-email"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(httpx, "post", client.post)
        deliver_code("patient@example.com", "381256")
    factory.assert_not_called()


def test_render_missing_key_never_falls_back_to_smtp(monkeypatch, smtp_account, caplog):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    factory, _ = smtp_account
    otp.check_otp_configuration()
    assert "RESEND_API_KEY" in caplog.text
    assert "synthetic-app-password" not in caplog.text
    assert not otp.email_configured()
    with pytest.raises(HTTPException) as exc:
        deliver_code("patient@example.com", "381256")
    assert exc.value.status_code == 503
    factory.assert_not_called()


@pytest.mark.parametrize("failure", ["timeout", "unavailable"])
def test_resend_retries_same_message_once_with_same_key(monkeypatch, resend_config, failure):
    requests = []

    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            if failure == "timeout":
                raise httpx.ReadTimeout("lost response", request=request)
            return httpx.Response(503)
        return httpx.Response(200, json={"id": "accepted"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(httpx, "post", client.post)
        deliver_code("patient@example.com", "123456")
        deliver_code("patient@example.com", "654321")
    first, retry, replacement = requests
    assert first.content == retry.content
    assert first.headers["Idempotency-Key"] == retry.headers["Idempotency-Key"]
    assert replacement.headers["Idempotency-Key"] != first.headers["Idempotency-Key"]


@pytest.mark.parametrize("payload", [{}, {"id": " "}, {"id": "email-example", "status": "failed"}])
def test_resend_requires_provider_acceptance(monkeypatch, resend_config, payload):
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))
    with httpx.Client(transport=transport) as client:
        monkeypatch.setattr(httpx, "post", client.post)
        with pytest.raises(HTTPException) as exc:
            deliver_code("recipient@example.com", "752839")
    assert exc.value.status_code == 503


@pytest.fixture
def email_api(monkeypatch, resend_config):
    database = mongomock.MongoClient(tz_aware=True)["mediconnect_email_test"]
    ensure_indexes(database)
    store = MongoStore(database)
    monkeypatch.setitem(app.dependency_overrides, get_store, lambda: store)
    monkeypatch.setenv("OTP_SECRET", "isolated tests only " * 3)
    with TestClient(app, base_url="https://testserver") as client:
        yield client, store


def test_account_verifies_email_code_sent_through_resend(monkeypatch, email_api):
    client, store = email_api
    signup = client.post("/api/v1/auth/patient-signup", json={
        "email": "patient@example.com", "password": "Orchard glacier lantern", "full_name": "Demo Patient", "phone": "98765 43210",
    })
    assert signup.status_code == 201
    user_id = signup.json()["id"]
    codes = iter([1234, 987654, 654321])
    monkeypatch.setattr(otp.secrets, "randbelow", lambda maximum: next(codes))
    sent = []

    def handle(request):
        fields = json.loads(request.content)
        assert fields["to"] == ["patient@example.com"]
        code, = re.findall(r"\b[0-9]{6}\b", fields["text"])
        sent.append(code)
        if len(sent) == 2:
            return httpx.Response(400, json={"message": "private provider details"})
        return httpx.Response(200, json={"id": "sandbox-email"})

    path = "/api/v1/auth/contacts/email"
    with httpx.Client(transport=httpx.MockTransport(handle)) as provider:
        monkeypatch.setattr(httpx, "post", provider.post)
        first = client.post(f"{path}/send")
        assert first.status_code == 200
        assert sent == ["001234"]
        assert sent[0] not in first.text
        assert store.get(User, user_id).email_code["digest"] != sent[0]
        assert client.post(f"{path}/send").status_code == 429
        store.update(User, {"_id": user_id}, {"email_code.sent_at": utcnow() - timedelta(minutes=2)})
        failed = client.post(f"{path}/send")
        assert failed.status_code == 503
        assert "private provider details" not in failed.text
        assert store.get(User, user_id).email_code is None
        assert client.post(f"{path}/send").status_code == 200
        assert sent == ["001234", "987654", "654321"]

    assert client.post(f"{path}/verify", json={"code": sent[0]}).status_code == 400
    verified = client.post(f"{path}/verify", json={"code": sent[-1]})
    assert verified.status_code == 200
    assert verified.json()["contacts"]["email"]["verified"] is True
    assert verified.json()["verification_required"] is False
    assert store.get(User, user_id).email_code is None


def test_guest_retries_an_email_delivery_failure_and_uses_the_code_once(monkeypatch, email_api):
    client, store = email_api
    store.insert(User(email="patient@example.com", full_name="Demo Patient", phone="+919876543210", role="patient",
                      password_hash=hash_password("testpass123"), email_verified_at=utcnow()))
    assert client.post("/api/v1/auth/login", json={"email": "patient@example.com", "password": "testpass123"}).status_code == 200
    codes = iter([123456, 752839])
    monkeypatch.setattr(otp.secrets, "randbelow", lambda maximum: next(codes))
    sent = []

    def handle(request):
        fields = json.loads(request.content)
        assert fields["to"] == ["guest@example.com"]
        code, = re.findall(r"\b[0-9]{6}\b", fields["text"])
        sent.append(code)
        if len(sent) == 1:
            return httpx.Response(400, json={"message": "private provider details"})
        return httpx.Response(200, json={"id": "sandbox-email"})

    email = {"email": "guest@example.com"}
    path = "/api/v1/guest/otp"
    with httpx.Client(transport=httpx.MockTransport(handle)) as provider:
        monkeypatch.setattr(httpx, "post", provider.post)
        failed = client.post(f"{path}/send", json=email)
        assert failed.status_code == 503
        assert "private provider details" not in failed.text
        assert store.find(GuestChallenge) == []
        delivered = client.post(f"{path}/send", json=email)
        assert delivered.status_code == 200

    assert sent == ["123456", "752839"]
    challenge = delivered.json()
    assert challenge.keys() == {"challenge", "expires_at", "resend_at"}
    verify = {**email, "challenge": challenge["challenge"], "code": sent[-1]}
    assert client.post(f"{path}/verify", json=verify).json() == email
    assert client.get("/api/v1/guest/session").json() == email
    assert client.post(f"{path}/verify", json=verify).status_code == 400


@pytest.fixture
def smtp_account(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setenv("OTP_EMAIL_PROVIDER", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "sender@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "synthetic-app-password")
    monkeypatch.setenv("OTP_EMAIL_FROM", "MediConnect <sender@gmail.com>")
    factory = MagicMock()
    smtp = factory.return_value.__enter__.return_value
    smtp.send_message.return_value = {}
    monkeypatch.setattr("app.contact_verification.smtplib.SMTP", factory)
    monkeypatch.setattr("app.contact_verification.smtplib.SMTP_SSL", factory)
    return factory, smtp


@pytest.mark.parametrize("port", [587, 465])
def test_smtp_authenticates_over_tls_and_sends_to_entered_email(monkeypatch, smtp_account, port):
    factory, smtp = smtp_account
    monkeypatch.setenv("SMTP_PORT", str(port))
    deliver_code("recipient@example.com", "381256")
    assert factory.call_args.args == ("smtp.gmail.com", port)
    assert factory.call_args.kwargs["timeout"] == 8
    if port == 587:
        smtp.starttls.assert_called_once()
        assert [call[0] for call in smtp.method_calls] == ["ehlo", "starttls", "ehlo", "login", "send_message"]
        assert smtp.starttls.call_args.kwargs["context"].check_hostname
    else:
        assert factory.call_args.kwargs["context"].check_hostname
        smtp.starttls.assert_not_called()
    smtp.login.assert_called_once_with("sender@gmail.com", "synthetic-app-password")
    email = smtp.send_message.call_args.args[0]
    assert str(email["To"]) == "recipient@example.com"
    assert str(email["From"]) == "MediConnect <sender@gmail.com>"
    assert "381256" in email.get_content()


@pytest.mark.parametrize("failure", ["authentication", "tls", "timeout", "recipient"])
def test_smtp_failures_return_safe_error(smtp_account, failure):
    _, smtp = smtp_account
    if failure == "authentication":
        smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, b"private provider details")
    elif failure == "tls":
        smtp.starttls.side_effect = smtplib.SMTPNotSupportedError("TLS unavailable")
    elif failure == "timeout":
        smtp.send_message.side_effect = TimeoutError("private request details")
    else:
        smtp.send_message.return_value = {"recipient@example.com": (550, b"rejected")}
    with pytest.raises(HTTPException) as exc:
        deliver_code("recipient@example.com", "381256")
    assert exc.value.status_code == 503
    assert "private" not in exc.value.detail


def test_smtp_missing_password_fails_before_connecting(monkeypatch, smtp_account):
    factory, _ = smtp_account
    monkeypatch.setenv("SMTP_PASSWORD", "")
    with pytest.raises(HTTPException) as exc:
        deliver_code("recipient@example.com", "381256")
    assert exc.value.status_code == 503
    factory.assert_not_called()


def test_notification_email_uses_smtp_with_its_own_subject_and_message_id(smtp_account):
    _, smtp = smtp_account
    deliver_email("recipient@example.com", "MediConnect update", "An appointment was cancelled.",
                  idempotency_key="notice-key")
    email = smtp.send_message.call_args.args[0]
    assert email["Subject"] == "MediConnect update"
    assert email["Message-ID"] == "<notice-key@mediconnect.local>"
    assert email.get_content().strip() == "An appointment was cancelled."
