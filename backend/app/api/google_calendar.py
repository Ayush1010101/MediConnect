import base64
import hashlib
import logging
import secrets
from datetime import timedelta
from urllib.parse import urlencode

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from .. import google_calendar as calendar, video_meetings
from ..db import MongoStore, get_store, utcnow
from ..models import DoctorProfile, GoogleCalendarConnection, GoogleCalendarState, LoginSession, User
from ..security import COOKIE_NAME, lock_account, require_role, token_hash

router = APIRouter(prefix="/doctor/google-calendar", tags=["doctor Google Calendar"])
doctor_session = require_role("doctor")
log = logging.getLogger(__name__)


@router.get("")
def connection_status(user: User = Depends(doctor_session), db: MongoStore = Depends(get_store)):
    if not calendar.enabled():
        return {"status": "disabled", "email": None}
    if not calendar.settings():
        return {"status": "unavailable", "email": None}
    connection = db.get(GoogleCalendarConnection, user.id)
    return {"status": connection.status if connection else "disconnected", "email": connection.email if connection else None,
            "booking_available": video_meetings.bookable()}


@router.post("/connect")
def connect(request: Request, user: User = Depends(doctor_session), db: MongoStore = Depends(get_store)):
    config = calendar.settings() if calendar.enabled() else None
    if not config:
        raise HTTPException(503, "Google Calendar is not configured.")
    if not db.get(DoctorProfile, user.id):
        raise HTTPException(404, "Practice profile not found")
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    nonce = secrets.token_urlsafe(32)
    session_hash = token_hash(request.cookies[COOKIE_NAME])
    db.insert(GoogleCalendarState(key=token_hash(state), doctor_id=user.id, session_hash=session_hash,
                                 verifier=verifier, nonce=nonce, expires_at=utcnow() + timedelta(minutes=10)))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    query = urlencode({"client_id": config.client_id, "redirect_uri": config.redirect_uri, "response_type": "code",
                       "scope": calendar.SCOPES, "access_type": "offline", "prompt": "consent select_account",
                       "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"})
    return {"authorization_url": f"{calendar.AUTHORIZE_URL}?{query}"}


@router.get("/callback", include_in_schema=False)
def callback(request: Request, state: str = "", code: str = "", error: str = "",
             user: User = Depends(doctor_session), db: MongoStore = Depends(get_store)):
    def redirect(result: str):
        path = "/practice" if user.admin_access else "/dashboard"
        return RedirectResponse(f"{path}?tab=slots&calendar={result}", status_code=303,
                                headers={"Referrer-Policy": "no-referrer"})

    config = calendar.settings() if calendar.enabled() else None
    if not config or not state:
        return redirect("failed")
    session_hash = token_hash(request.cookies[COOKIE_NAME])
    match = {"_id": token_hash(state), "doctor_id": user.id, "session_hash": session_hash,
             "expires_at": {"$gt": utcnow()}}
    pending = db.update(GoogleCalendarState, {**match, "claimed": False}, {"claimed": True})
    if not pending:
        return redirect("failed")
    if error or not code:
        db.delete(pending)
        return redirect("denied" if error == "access_denied" else "failed")
    try:
        subject, email, refresh_token = calendar.authorize(config, code, pending.verifier, pending.nonce)
    except (calendar.CalendarAuthorizationError, httpx.HTTPError, ValueError, KeyError):
        db.delete(pending)
        return redirect("failed")

    def save(tx):
        account = lock_account(tx, {"_id": user.id, "role": "doctor", "suspended_at": None,
                                    "session_generation": user.session_generation})
        session = tx.get(LoginSession, session_hash)
        if not account or not session or not tx.get(DoctorProfile, user.id):
            return False
        if not tx.delete_one(GoogleCalendarState, {"_id": pending.key, "claimed": True, "expires_at": {"$gt": utcnow()}}):
            return False
        values = {"subject": subject, "email": email, "refresh_token": refresh_token, "status": "connected"}
        if not tx.update(GoogleCalendarConnection, {"_id": user.id}, values):
            tx.insert(GoogleCalendarConnection(doctor_id=user.id, **values))
        video_meetings.resume(tx, user.id, subject)
        return True

    return redirect("connected" if db.run_transaction(save) else "failed")


@router.delete("", status_code=204)
def disconnect(user: User = Depends(doctor_session), db: MongoStore = Depends(get_store)):
    def remove(tx):
        account = lock_account(tx, {"_id": user.id, "role": "doctor", "suspended_at": None,
                                    "session_generation": user.session_generation})
        if not account:
            raise HTTPException(401, "Please sign in again")
        tx.database.googlecalendarstates.delete_many({"doctor_id": user.id}, session=tx.session)
        connection = tx.get(GoogleCalendarConnection, user.id)
        if connection:
            tx.delete(connection)
        return connection

    connection = db.run_transaction(remove)
    config = calendar.settings()
    if connection and config:
        try:
            calendar.revoke(config, connection)
        except (httpx.HTTPError, InvalidToken):
            log.warning("Google Calendar grant revocation did not finish (doctor %s)", user.id)
    return Response(status_code=204)
