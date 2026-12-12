import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import db, google_calendar, payments, video_meetings
from .api import admin, appointments, auth, doctors, guests, notifications
from .api import google_calendar as google_calendar_routes
from .api import prescriptions as prescription_routes
from .contact_verification import check_otp_configuration, email_configured
from .db import MongoStore, get_store
from .notifications import email_enabled, process_notification_email
from .prescriptions import process_prescriptions, settings as prescription_settings
from .refunds import process_refunds


def reconcile_payments():
    store = db.store()
    appointments.reconcile_due_orders(store)
    process_refunds(store)


async def payment_loop():
    while True:
        await asyncio.sleep(15)
        try:
            await asyncio.to_thread(reconcile_payments)
        except Exception as exc:
            logging.getLogger(__name__).warning("Payment reconciliation could not run (%s)", type(exc).__name__)


async def prescription_loop():
    while True:
        await asyncio.sleep(15)
        try:
            await asyncio.to_thread(lambda: process_prescriptions(db.store()))
        except Exception as exc:
            logging.getLogger(__name__).warning("Prescription worker could not run (%s)", type(exc).__name__)


async def notification_email_loop():
    while True:
        try:
            await asyncio.to_thread(lambda: process_notification_email(db.store()))
        except Exception as exc:
            logging.getLogger(__name__).warning("Notification email worker could not run (%s)", type(exc).__name__)
        await asyncio.sleep(15)


async def video_meeting_loop(config: google_calendar.Settings):
    while True:
        try:
            await asyncio.to_thread(lambda: video_meetings.process_video_meetings(db.store(), config))
        except Exception as exc:
            logging.getLogger(__name__).warning("Google Meet worker could not run (%s)", type(exc).__name__)
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    tasks = []
    if get_store not in _app.dependency_overrides:
        check_otp_configuration()
        if payments.configured():
            tasks.append(asyncio.create_task(payment_loop()))
        if (os.getenv("PRESCRIPTION_GOOGLE_PROJECT") or os.getenv("GEMINI_API_KEY")
                or os.getenv("PRESCRIPTIONS_ENABLED") == "1"):
            tasks.append(asyncio.create_task(prescription_loop()))
        if os.getenv("PRESCRIPTIONS_ENABLED") == "1" and not prescription_settings():
            logging.getLogger(__name__).warning("Prescription uploads are disabled because configuration is incomplete.")
        if email_enabled():
            if email_configured():
                tasks.append(asyncio.create_task(notification_email_loop()))
            else:
                logging.getLogger(__name__).warning("Notification email is enabled but the email provider is not configured.")
        calendar_config = google_calendar.settings()
        if calendar_config:
            tasks.append(asyncio.create_task(video_meeting_loop(calendar_config)))
        if google_calendar.enabled() and not video_meetings.bookable():
            logging.getLogger(__name__).warning("Google Meet bookings require Google Calendar and notification email configuration.")
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(title="MediConnect API", version="1.0", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, error: RequestValidationError):
    issues = [{key: issue[key] for key in ("loc", "msg", "type")} for issue in error.errors()]
    return JSONResponse({"detail": issues}, status_code=422)


@app.middleware("http")
async def same_origin_writes(request: Request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        allowed = {item.strip() for item in os.getenv("ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")}
        allowed.add(str(request.base_url).rstrip("/"))
        host = request.headers.get("host", "")
        if host:
            allowed.update({f"https://{host}", f"http://{host}"})
        if origin and origin not in allowed:
            return JSONResponse({"detail": "Origin not allowed"}, status_code=403)
    response = await call_next(request)
    if request.url.path.startswith("/api/v1/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(auth.router, prefix="/api/v1")
app.include_router(doctors.router, prefix="/api/v1")
app.include_router(appointments.router, prefix="/api/v1")
app.include_router(notifications.router, prefix="/api/v1")
app.include_router(prescription_routes.router, prefix="/api/v1")
app.include_router(admin.router, prefix="/api/v1")
app.include_router(guests.router, prefix="/api/v1")
app.include_router(google_calendar_routes.router, prefix="/api/v1")


@app.get("/api/v1/health")
def health(db: MongoStore = Depends(get_store)):
    db.database.command("ping")
    return {"status": "ok"}


static_dir = Path(__file__).resolve().parent / "static"
if (static_dir / "index.html").is_file() and (static_dir / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def frontend(path: str):
        if path == "api" or path.startswith("api/"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if path in {"lumiaq", "lumiaq/"}:
            path = "lumiaq/index.html"
        target = (static_dir / path).resolve()
        if target.is_relative_to(static_dir) and target.is_file():
            return FileResponse(target)
        return FileResponse(static_dir / "index.html")
