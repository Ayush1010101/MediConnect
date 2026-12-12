import base64
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request, Response, status
from pymongo.errors import DuplicateKeyError
from zxcvbn import zxcvbn

from .db import MongoStore, as_utc, get_store, utcnow
from .models import AuthRateLimit, LoginSession, User

COOKIE_NAME = "mediconnect_session"
VERIFICATION_COOKIE = "mediconnect_verification"
VERIFICATION_PATH = "/api/v1/auth"
SESSION_LIFETIME = timedelta(days=7)
VERIFICATION_LIFETIME = timedelta(hours=1)


def require_strong_password(password: str) -> None:
    # Bound the strength estimator's work. The full password is still used for hashing.
    sample = password.strip()[:72]
    if not sample or zxcvbn(sample)["guesses"] < 10_000_000:
        raise HTTPException(422, "This password is easy to guess. Try a longer passphrase with unrelated words.")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, salt_text, digest_text = stored.split("$")
        if algorithm != "scrypt":
            return False
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_text), n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, base64.b64decode(digest_text))
    except (ValueError, TypeError):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def lock_account(db: MongoStore, query: dict) -> User | None:
    # Use the same write as booking reservations to serialize changes with account removal.
    return db.update(User, query, {}, increments={"booking_version": 1})


def session_key(token: str, *, verification_only: bool) -> str:
    return token_hash(f"contact-verification:{token}" if verification_only else token)


def create_session(db: MongoStore, user: User, *, verification_only: bool = False) -> str:
    token = secrets.token_urlsafe(32)
    lifetime = VERIFICATION_LIFETIME if verification_only else SESSION_LIFETIME

    def create(tx):
        account = lock_account(tx, {"_id": user.id, "suspended_at": None})
        if (not account or account.session_generation != user.session_generation
                or contact_verification_required(account) != verification_only):
            raise HTTPException(401, "Please sign in again")
        tx.insert(LoginSession(token_hash=session_key(token, verification_only=verification_only),
                               user_id=user.id, expires_at=utcnow() + lifetime,
                               generation=user.session_generation))

    db.run_transaction(create)
    return token


def set_session_cookie(response: Response, token: str, *, verification_only: bool = False) -> None:
    lifetime = VERIFICATION_LIFETIME if verification_only else SESSION_LIFETIME
    response.set_cookie(VERIFICATION_COOKIE if verification_only else COOKIE_NAME, token,
                        httponly=True, secure=os.getenv("APP_ENV") == "production", samesite="lax",
                        max_age=int(lifetime.total_seconds()), path=VERIFICATION_PATH if verification_only else "/")


def issue_session(response: Response, db: MongoStore, user: User, *, verification_only: bool = False) -> None:
    token = create_session(db, user, verification_only=verification_only)
    set_session_cookie(response, token, verification_only=verification_only)


def clear_session(request: Request, response: Response, db: MongoStore, *, verification_only: bool) -> None:
    cookie = VERIFICATION_COOKIE if verification_only else COOKIE_NAME
    token = request.cookies.get(cookie)
    if token:
        db.delete_one(LoginSession, {"_id": session_key(token, verification_only=verification_only)})
        response.delete_cookie(cookie, path=VERIFICATION_PATH if verification_only else "/")


def load_session_user(request: Request, db: MongoStore, *, verification_only: bool) -> User:
    message = "Sign in to resume verification" if verification_only else "Please sign in"
    token = request.cookies.get(VERIFICATION_COOKIE if verification_only else COOKIE_NAME)
    login = db.get(LoginSession, session_key(token, verification_only=verification_only)) if token else None
    if not login or as_utc(login.expires_at) <= utcnow():
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, message)
    user = db.get(User, login.user_id)
    if (not user or user.suspended_at or login.generation != user.session_generation
            or contact_verification_required(user) != verification_only):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, message)
    if not verification_only and user.role in {"patient", "doctor"}:
        # Reject sign-in cookies issued before the email was verified.
        issued_at = as_utc(login.expires_at) - SESSION_LIFETIME
        if issued_at < as_utc(user.email_verified_at):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, message)
    return user


def contact_verification_required(user: User) -> bool:
    return user.role in {"patient", "doctor"} and user.email_verified_at is None


def current_user(request: Request, db: MongoStore = Depends(get_store)) -> User:
    return load_session_user(request, db, verification_only=False)


def limit_requests(db: MongoStore, scope: str, identity: str, *, limit: int, seconds: int) -> None:
    now = int(utcnow().timestamp())
    ends_at = now - now % seconds + seconds
    key = token_hash(f"{scope}:{ends_at}:{identity}")
    try:
        db.database["authratelimits"].update_one(
            {"_id": key, "count": {"$lt": limit}},
            {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": datetime.fromtimestamp(ends_at, timezone.utc)}},
            upsert=True,
        )
    except DuplicateKeyError:
        # Concurrent first requests can both try the insert. Retry against the existing counter.
        updated = db.database["authratelimits"].update_one({"_id": key, "count": {"$lt": limit}}, {"$inc": {"count": 1}})
        if not updated.modified_count:
            raise HTTPException(429, "Too many attempts. Try again later.",
                                headers={"Retry-After": str(ends_at - now)}) from None


def request_source(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def has_patient_access(user: User) -> bool:
    return user.role in {"patient", "admin"} or user.admin_access


def require_role(role: str):
    def dependency(user: User = Depends(current_user)) -> User:
        if (user.role != role and not (role == "admin" and user.admin_access)
                and not (role == "patient" and has_patient_access(user))):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not allowed")
        return user
    return dependency
