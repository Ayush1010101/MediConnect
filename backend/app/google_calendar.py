"""Google OAuth and Calendar requests made on behalf of a connected doctor."""

import os
from dataclasses import dataclass, field
from functools import partial
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from google.auth import exceptions as google_errors
from google.auth.transport.requests import Request
from google.oauth2 import id_token

from .db import MongoStore, as_utc
from .models import GoogleCalendarConnection, Slot

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOCATION_URL = "https://oauth2.googleapis.com/revoke"
CALENDAR_URL = "https://www.googleapis.com/calendar/v3/calendars/primary"
CALLBACK_PATH = "/api/v1/doctor/google-calendar/callback"
CALENDAR_SCOPES = {"https://www.googleapis.com/auth/calendar.events.owned",
                   "https://www.googleapis.com/auth/calendar.calendars.readonly"}
SCOPES = "openid email " + " ".join(sorted(CALENDAR_SCOPES))
TIMEOUT = 8


@dataclass(frozen=True)
class Settings:
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str
    cipher: Fernet = field(repr=False)


class CalendarAuthorizationError(Exception):
    """The doctor must authorize a Meet-capable Google Calendar again."""


def enabled() -> bool:
    return os.getenv("GOOGLE_MEET_ENABLED") == "1"


def settings() -> Settings | None:
    client_id = os.getenv("GOOGLE_CALENDAR_CLIENT_ID", "").strip()
    secret = os.getenv("GOOGLE_CALENDAR_CLIENT_SECRET", "").strip()
    redirect = os.getenv("GOOGLE_CALENDAR_REDIRECT_URI", "").strip()
    key = os.getenv("GOOGLE_CALENDAR_TOKEN_KEY", "").strip()
    if not all((client_id, secret, redirect, key)):
        return None
    try:
        url = urlsplit(redirect)
        local = os.getenv("APP_ENV") != "production" and url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (url.path != CALLBACK_PATH or not url.hostname or url.username or url.password or url.query or url.fragment
                or (url.scheme != "https" and not (local and url.scheme == "http"))):
            return None
        return Settings(client_id, secret, redirect, Fernet(key.encode()))
    except ValueError:
        return None


def connected(db: MongoStore, doctor_id: int) -> bool:
    return bool(db.first(GoogleCalendarConnection, {"_id": doctor_id, "status": "connected"}))


def _token(config: Settings, **data) -> dict:
    response = httpx.post(TOKEN_URL, data={**data, "client_id": config.client_id,
                                         "client_secret": config.client_secret}, timeout=TIMEOUT)
    if response.status_code == 400 and response.json().get("error") in {"invalid_grant", "invalid_scope"}:
        raise CalendarAuthorizationError
    response.raise_for_status()
    return response.json()


def _api(method: str, path: str, access_token: str, **options) -> httpx.Response:
    response = httpx.request(method, f"{CALENDAR_URL}{path}",
                             headers={"Authorization": f"Bearer {access_token}"}, timeout=TIMEOUT, **options)
    if response.status_code in {401, 403}:
        if response.status_code == 403:
            reasons = {error.get("reason") for error in response.json().get("error", {}).get("errors", [])}
            if reasons & {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded"}:
                response.raise_for_status()
        raise CalendarAuthorizationError
    return response


def authorize(config: Settings, code: str, verifier: str, nonce: str) -> tuple[str, str, str]:
    token = _token(config, code=code, code_verifier=verifier, grant_type="authorization_code",
                   redirect_uri=config.redirect_uri)
    if not CALENDAR_SCOPES.issubset(token.get("scope", "").split()) or not all(
            token.get(field) for field in ("access_token", "refresh_token", "id_token")):
        raise CalendarAuthorizationError
    try:
        claims = id_token.verify_oauth2_token(token["id_token"], partial(Request(), timeout=TIMEOUT), config.client_id)
    except (ValueError, google_errors.GoogleAuthError):
        raise CalendarAuthorizationError from None
    if (claims.get("nonce") != nonce or claims.get("email_verified") is not True
            or not claims.get("sub") or not claims.get("email")):
        raise CalendarAuthorizationError
    response = _api("GET", "", token["access_token"], params={"fields": "conferenceProperties"})
    response.raise_for_status()
    if "hangoutsMeet" not in response.json().get("conferenceProperties", {}).get("allowedConferenceSolutionTypes", []):
        raise CalendarAuthorizationError
    return claims["sub"], claims["email"], config.cipher.encrypt(token["refresh_token"].encode()).decode()


def fresh_access_token(db: MongoStore, config: Settings, connection: GoogleCalendarConnection) -> str:
    token_match = {"_id": connection.doctor_id, "refresh_token": connection.refresh_token, "status": "connected"}
    try:
        refresh_token = config.cipher.decrypt(connection.refresh_token.encode()).decode()
        token = _token(config, refresh_token=refresh_token, grant_type="refresh_token")
    except (CalendarAuthorizationError, InvalidToken):
        db.update(GoogleCalendarConnection, token_match, {"status": "reconnect"})
        raise CalendarAuthorizationError from None
    if token.get("refresh_token"):
        if not db.update(GoogleCalendarConnection, token_match,
                         {"refresh_token": config.cipher.encrypt(token["refresh_token"].encode()).decode()}):
            raise CalendarAuthorizationError
    return token["access_token"]


def revoke(config: Settings, connection: GoogleCalendarConnection) -> None:
    refresh_token = config.cipher.decrypt(connection.refresh_token.encode()).decode()
    httpx.post(REVOCATION_URL, data={"token": refresh_token}, timeout=TIMEOUT).raise_for_status()


def _get_event(access_token: str, event_id: str) -> dict | None:
    response = _api("GET", f"/events/{event_id}", access_token)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


def ensure_event(access_token: str, event_id: str, slot: Slot) -> dict | None:
    event = _get_event(access_token, event_id)
    if event is not None:
        return event
    response = _api("POST", "/events", access_token, params={"conferenceDataVersion": 1, "sendUpdates": "none"},
                    json={"id": event_id, "summary": "MediConnect appointment", "visibility": "private",
                          "start": {"dateTime": as_utc(slot.start_at).isoformat()},
                          "end": {"dateTime": as_utc(slot.end_at).isoformat()}, "guestsCanInviteOthers": False,
                          "conferenceData": {"createRequest": {"requestId": event_id,
                                             "conferenceSolutionKey": {"type": "hangoutsMeet"}}}})
    if response.status_code == 409:
        return _get_event(access_token, event_id)
    response.raise_for_status()
    return response.json()


def invite_patient(access_token: str, event_id: str, event: dict, email: str) -> None:
    attendees = [event.get("organizer", {}), *event.get("attendees", [])]
    if any(attendee.get("email", "").casefold() == email.casefold() for attendee in attendees):
        return
    response = _api("PATCH", f"/events/{event_id}", access_token,
                    params={"conferenceDataVersion": 1, "sendUpdates": "all"},
                    json={"attendees": [{"email": email}]})
    response.raise_for_status()


def delete_event(access_token: str, event_id: str) -> None:
    response = _api("DELETE", f"/events/{event_id}", access_token, params={"sendUpdates": "all"})
    if response.status_code not in {404, 410}:
        response.raise_for_status()
