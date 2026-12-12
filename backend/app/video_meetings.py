"""Provision one Google Meet conference per paid registered video appointment."""

import logging
import re
import secrets
from datetime import timedelta

import httpx
from fastapi import HTTPException

from . import google_calendar as calendar
from .contact_verification import email_configured
from .db import MongoStore, as_utc, utcnow
from .models import Appointment, GoogleCalendarConnection, Slot, User, VideoMeeting
from .notifications import add_notice, email_enabled

log = logging.getLogger(__name__)
LEASE = timedelta(minutes=2)
JOIN_GRACE = timedelta(minutes=30)
RETRY_SECONDS = (15, 30, 60, 120, 300)
MEET_URL = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")


def bookable() -> bool:
    return bool(calendar.settings() and email_enabled() and email_configured())


def require_connection(db: MongoStore, doctor_id: int, *, verify_access: bool = False) -> None:
    config = calendar.settings()
    connection = db.get(GoogleCalendarConnection, doctor_id)
    if not config or not bookable() or not connection or connection.status != "connected":
        raise HTTPException(409, "Video visits are currently unavailable for this doctor.")
    if verify_access:
        try:
            calendar.fresh_access_token(db, config, connection)
        except calendar.CalendarAuthorizationError:
            raise HTTPException(409, "Video visits are currently unavailable for this doctor.") from None
        except (httpx.HTTPError, ValueError, KeyError):
            raise HTTPException(503, "Google Calendar is temporarily unavailable. Try again shortly.") from None


def reserve(db: MongoStore, item: Appointment) -> None:
    db.insert(VideoMeeting(appointment_id=item.id, doctor_id=item.doctor_id, event_id=secrets.token_hex(16)))


def queue(db: MongoStore, item: Appointment, now) -> None:
    if item.mode == "online" and item.patient_id and not item.room_name:
        db.update(VideoMeeting, {"_id": item.id, "status": "reserved"}, {"status": "queued", "next_attempt_at": now})


def cancel(db: MongoStore, appointment_id: int) -> None:
    meeting = db.get(VideoMeeting, appointment_id)
    if meeting:
        db.update(VideoMeeting, {"_id": appointment_id}, {"status": "cancel_queued" if meeting.organizer_subject else "cancelled",
                  "next_attempt_at": utcnow() if meeting.organizer_subject else None, "url": None, "attempts": 0})


def resume(db: MongoStore, doctor_id: int, subject: str) -> None:
    eligible = {"doctor_id": doctor_id, "next_attempt_at": None, "organizer_subject": {"$in": [None, subject]}}
    db.database.videomeetings.update_many({**eligible, "status": "reconnect"},
        {"$set": {"status": "queued", "next_attempt_at": utcnow(), "attempts": 0}}, session=db.session)
    db.database.videomeetings.update_many({**eligible, "status": "cancel_queued"},
        {"$set": {"next_attempt_at": utcnow(), "attempts": 0}}, session=db.session)


def state(db: MongoStore, item: Appointment) -> str | None:
    if item.mode != "online" or item.room_name or item.status != "confirmed":
        return None
    meeting = db.get(VideoMeeting, item.id)
    if not meeting:
        return None
    if meeting.status == "ready":
        return "ready"
    return "preparing" if meeting.status in {"reserved", "queued"} else "unavailable"


def _finish(db: MongoStore, meeting: VideoMeeting, url: str) -> None:
    def publish(tx):
        item = tx.get(Appointment, meeting.appointment_id)
        if not item or item.status != "confirmed":
            return
        ready = tx.update(VideoMeeting, {"_id": meeting.appointment_id, "status": "queued",
                                         "lease_token": meeting.lease_token, "lease_until": {"$gt": utcnow()}},
                          {"status": "ready", "url": url, "next_attempt_at": None})
        if ready:
            add_notice(tx, item.patient_id, "patient_video_ready", "Your Google Meet link is ready.",
                       appointment_id=item.id, force_email=True)
            add_notice(tx, item.doctor_id, "doctor_video_ready", "Your Google Meet link is ready.",
                       appointment_id=item.id, force_email=True)

    db.run_transaction(publish)


def _run_job(db: MongoStore, config: calendar.Settings, meeting: VideoMeeting) -> None:
    match = {"_id": meeting.appointment_id, "status": meeting.status, "lease_token": meeting.lease_token}
    item = db.get(Appointment, meeting.appointment_id)
    slot = db.get(Slot, item.slot_id) if item else None
    cleanup = meeting.status == "cancel_queued"
    if not cleanup and (not item or item.status != "confirmed" or not slot or as_utc(slot.end_at) + JOIN_GRACE <= utcnow()):
        db.update(VideoMeeting, match, {"status": "unavailable", "next_attempt_at": None})
        return
    connection = db.get(GoogleCalendarConnection, meeting.doctor_id)
    if not connection or connection.status != "connected" or (meeting.organizer_subject and connection.subject != meeting.organizer_subject):
        db.update(VideoMeeting, match, {"status": "cancel_queued" if cleanup else "reconnect", "next_attempt_at": None})
        return
    if not cleanup and not meeting.organizer_subject:
        if not db.update(VideoMeeting, match, {"organizer_subject": connection.subject}):
            return
    try:
        access_token = calendar.fresh_access_token(db, config, connection)
        if cleanup:
            calendar.delete_event(access_token, meeting.event_id)
            db.update(VideoMeeting, match, {"status": "cancelled", "next_attempt_at": None})
            return
        patient = db.get(User, item.patient_id)
        if not patient or not patient.email_verified_at:
            db.update(VideoMeeting, match, {"status": "unavailable", "next_attempt_at": None})
            return
        event = calendar.ensure_event(access_token, meeting.event_id, slot)
        event_cancelled = (event or {}).get("status") == "cancelled"
        conference = (event or {}).get("conferenceData", {})
        status = conference.get("createRequest", {}).get("status", {}).get("statusCode")
        url = next((entry.get("uri", "") for entry in conference.get("entryPoints", [])
                    if entry.get("entryPointType") == "video"), "")
        if not event_cancelled and status in {None, "success"} and isinstance(url, str) and MEET_URL.fullmatch(url):
            if db.first(VideoMeeting, {**match, "lease_until": {"$gt": utcnow()}}):
                calendar.invite_patient(access_token, meeting.event_id, event, patient.email)
                _finish(db, meeting, url)
            return
        retry = status != "failure" and not event_cancelled
    except calendar.CalendarAuthorizationError:
        db.update(GoogleCalendarConnection, {"_id": connection.doctor_id, "refresh_token": connection.refresh_token},
                  {"status": "reconnect"})
        db.update(VideoMeeting, match, {"status": "cancel_queued" if cleanup else "reconnect", "next_attempt_at": None})
        log.warning("Google Calendar needs authorization (appointment %s)", meeting.appointment_id)
        return
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        retry = status_code in {403, 408, 409, 429} or status_code >= 500
    except (httpx.RequestError, ValueError, KeyError):
        retry = True

    retry_index = meeting.attempts - 1
    if retry and retry_index < len(RETRY_SECONDS):
        db.update(VideoMeeting, match, {"next_attempt_at": utcnow() + timedelta(seconds=RETRY_SECONDS[retry_index])})
    else:
        db.update(VideoMeeting, match, {"status": "cancel_queued" if cleanup else "unavailable", "next_attempt_at": None})
        log.warning("Google Meet %s failed (appointment %s)", "cancellation" if cleanup else "creation", meeting.appointment_id)


def process_video_meetings(db: MongoStore, config: calendar.Settings, *, limit: int = 10) -> None:
    now = utcnow()
    due = {"status": {"$in": ["queued", "cancel_queued"]}, "next_attempt_at": {"$lte": now},
           "$or": [{"lease_until": None}, {"lease_until": {"$lte": now}}]}
    for candidate in db.find(VideoMeeting, due, sort=[("next_attempt_at", 1)], limit=limit):
        lease = secrets.token_hex(16)
        claimed = db.update(VideoMeeting, {**due, "_id": candidate.appointment_id},
                            {"lease_token": lease, "lease_until": utcnow() + LEASE}, increments={"attempts": 1})
        if claimed:
            try:
                _run_job(db, config, claimed)
            finally:
                db.update(VideoMeeting, {"_id": claimed.appointment_id, "lease_token": lease},
                          {"lease_token": None, "lease_until": None})
