from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import EmailStr, TypeAdapter, ValidationError
from pymongo.errors import DuplicateKeyError

from .. import password_reset
from ..contact_verification import check_code, contact_status, send_code
from ..db import MongoStore, get_store
from ..models import DoctorProfile, PasswordResetChallenge, User, VerificationCheck
from ..notifications import add_notice
from ..registry import RegistryResult, lookup_registration, normalized
from ..schemas import (ContactCodeInput, ContactUpdate, DoctorRegistrationLookup, DoctorSignup,
                       LoginInput, PasswordChangeInput, PasswordResetInput, PasswordResetRequest, PatientSignup)
from ..security import (clear_session, contact_verification_required, create_session, current_user, hash_password,
                        issue_session, limit_requests, load_session_user, request_source, require_strong_password,
                        set_session_cookie, verify_password)

router = APIRouter(prefix="/auth", tags=["accounts"])
DUMMY_PASSWORD_HASH = hash_password("unused password for unknown accounts")
EMAIL_ADDRESS = TypeAdapter(EmailStr)


def user_dict(user: User, db: MongoStore) -> dict:
    profile = db.get(DoctorProfile, user.id) if user.role == "doctor" else None
    return {"id": user.id, "email": user.email, "full_name": user.full_name, "phone": user.phone,
            "role": "admin" if user.admin_access else user.role,
            "practice_access": user.role == "doctor",
            "verification_status": profile.verification_status if profile else None,
            "verification_required": contact_verification_required(user),
            "contacts": {"email": contact_status(user)}}


@router.post("/patient-signup", status_code=201)
def patient_signup(data: PatientSignup, request: Request, response: Response, db: MongoStore = Depends(get_store)):
    limit_requests(db, "signup-source", request_source(request), limit=12, seconds=3600)
    require_strong_password(data.password)
    user = User(email=data.email.lower(), full_name=data.full_name.strip(), phone=data.phone.strip(),
                password_hash=hash_password(data.password), role="patient")
    try:
        db.insert(user)
    except DuplicateKeyError:
        raise HTTPException(409, "Email is already registered") from None
    issue_session(response, db, user, verification_only=True)
    clear_session(request, response, db, verification_only=False)
    return user_dict(user, db)


@router.post("/doctor-registration-lookup", response_model=RegistryResult, response_model_exclude={"matched_name"})
def doctor_registration_lookup(data: DoctorRegistrationLookup, request: Request, db: MongoStore = Depends(get_store)):
    limit_requests(db, "doctor-registration-lookup", request_source(request), limit=12, seconds=600)
    if not normalized(data.council) or not normalized(data.registration_number):
        raise HTTPException(422, "Enter a council and registration number containing letters or digits")
    return lookup_registration(data.registration_number, data.council, data.full_name)


@router.post("/doctor-signup", status_code=201)
def doctor_signup(data: DoctorSignup, request: Request, response: Response, db: MongoStore = Depends(get_store)):
    limit_requests(db, "signup-source", request_source(request), limit=12, seconds=3600)
    require_strong_password(data.password)
    council_key = normalized(data.council)
    registration_key = normalized(data.registration_number)
    if not council_key or not registration_key:
        raise HTTPException(422, "Enter a council and registration number containing letters or digits")
    if db.first(DoctorProfile, {"council_key": council_key, "registration_key": registration_key}):
        raise HTTPException(409, "This registration is already in use")
    result = lookup_registration(data.registration_number, data.council, data.full_name) if data.confirm_registry_match else None
    matched = result is not None and result.status == "matched"
    user = User(email=data.email.lower(), full_name=data.full_name.strip(), phone=data.phone.strip(),
                password_hash=hash_password(data.password), role="doctor")
    try:
        with db.transaction() as tx:
            tx.insert(user)
            tx.insert(DoctorProfile(user_id=user.id, council=data.council.strip(), registration_number=data.registration_number.strip(),
                                    registration_date=data.registration_date, qualifications=data.qualifications.strip(),
                                    specialty=data.specialty.strip(), experience_years=data.experience_years,
                                    clinic_name=data.clinic_name.strip(), clinic_address=data.clinic_address.strip(),
                                    city=data.city.strip(), bio=data.bio.strip(), clinic_fee_paise=data.clinic_fee_rupees * 100,
                                    online_fee_paise=data.online_fee_rupees * 100,
                                    verification_status="published" if matched else "pending",
                                    verification_method="registry_matched" if matched else "",
                                    council_key=council_key, registration_key=registration_key,
                                    hide_until_contacts_verified=True))
            if result is not None:
                tx.insert(VerificationCheck(doctor_id=user.id, result=result.status, source_url=result.source_url,
                                            matched_name=result.matched_name, detail=result.detail))
            add_notice(tx, user.id, "registration_matched" if matched else "application_pending",
                       "Your registration matched the NMC register." if matched else "Your profile is pending admin review.")
    except DuplicateKeyError:
        raise HTTPException(409, "Email or medical registration is already in use") from None
    issue_session(response, db, user, verification_only=True)
    clear_session(request, response, db, verification_only=False)
    return user_dict(user, db)


@router.post("/login")
def login(data: LoginInput, request: Request, response: Response, db: MongoStore = Depends(get_store)):
    email = data.email.lower()
    source = request_source(request)
    limit_requests(db, "login-source", source, limit=60, seconds=600)
    limit_requests(db, "login-account-source", f"{source}:{email}", limit=10, seconds=600)
    user = db.first(User, {"email": email})
    password_matches = verify_password(data.password, user.password_hash if user else DUMMY_PASSWORD_HASH)
    if user is None:
        raise HTTPException(401, "No account is registered with this email. Create an account first.")
    if not password_matches:
        raise HTTPException(401, "Invalid email or password")
    if user.suspended_at:
        raise HTTPException(403, "This account is suspended. Contact MediConnect for assistance.")
    if data.role and user.role in {"patient", "doctor"} and user.role != data.role:
        raise HTTPException(403, f"Choose {user.role.title()} to sign in with this account.")
    pending = contact_verification_required(user)
    issue_session(response, db, user, verification_only=pending)
    clear_session(request, response, db, verification_only=not pending)
    return user_dict(user, db)


@router.post("/logout")
def logout(request: Request, response: Response, db: MongoStore = Depends(get_store)):
    clear_session(request, response, db, verification_only=False)
    clear_session(request, response, db, verification_only=True)
    return {"ok": True}


@router.post("/password-reset/request", status_code=202)
def request_password_reset(data: PasswordResetRequest, request: Request, background_tasks: BackgroundTasks,
                           db: MongoStore = Depends(get_store)):
    password_reset.request_reset(db, data.email.lower(), request_source(request), background_tasks)
    return {"ok": True}


@router.post("/password-reset/confirm", status_code=204)
def confirm_password_reset(data: PasswordResetInput, request: Request, db: MongoStore = Depends(get_store)):
    password_reset.reset_password(db, data.email.lower(), data.code, data.password, request_source(request))


@router.post("/password-change", status_code=204)
def change_password(data: PasswordChangeInput, request: Request, response: Response,
                    user: User = Depends(current_user), db: MongoStore = Depends(get_store)):
    limit_requests(db, "password-change-source", request_source(request), limit=40, seconds=900)
    limit_requests(db, "password-change-account", str(user.id), limit=10, seconds=900)
    if not verify_password(data.current_password, user.password_hash):
        raise HTTPException(403, "Your current password is incorrect.")
    if data.new_password == data.current_password:
        raise HTTPException(422, "Choose a password different from your current password.")
    require_strong_password(data.new_password)
    new_hash = hash_password(data.new_password)

    def change(tx):
        current = {"_id": user.id, "suspended_at": None, "password_hash": user.password_hash,
                   "session_generation": user.session_generation or {"$in": [0, None]}}
        updated = tx.update(User, current, {"password_hash": new_hash}, increments={"session_generation": 1})
        if not updated:
            raise HTTPException(401, "Please sign in again")
        tx.delete_one(PasswordResetChallenge, {"user_id": user.id})
        return create_session(tx, updated)

    set_session_cookie(response, db.run_transaction(change))


@router.get("/me")
def me(user: User = Depends(current_user), db: MongoStore = Depends(get_store)):
    return user_dict(user, db)


def require_contact_onboarding(request: Request, db: MongoStore = Depends(get_store)) -> User:
    return load_session_user(request, db, verification_only=True)


@router.get("/verification")
def verification(user: User = Depends(require_contact_onboarding), db: MongoStore = Depends(get_store)):
    return user_dict(user, db)


@router.post("/contacts/email/send")
def send_contact_code(request: Request, user: User = Depends(require_contact_onboarding),
                      db: MongoStore = Depends(get_store)):
    return user_dict(send_code(db, user, request_source(request)), db)


@router.post("/contacts/email/verify")
def verify_contact_code(data: ContactCodeInput, request: Request, response: Response,
                        user: User = Depends(require_contact_onboarding),
                        db: MongoStore = Depends(get_store)):
    user = check_code(db, user, data.code)
    if not contact_verification_required(user):
        issue_session(response, db, user)
        clear_session(request, response, db, verification_only=True)
    return user_dict(user, db)


@router.put("/contacts/email")
def edit_contact(data: ContactUpdate, request: Request,
                 user: User = Depends(require_contact_onboarding), db: MongoStore = Depends(get_store)):
    if user.email_verified_at:
        raise HTTPException(409, "This email has already been verified")
    try:
        value = EMAIL_ADDRESS.validate_python(data.value).lower()
    except ValidationError:
        raise HTTPException(422, "Enter a valid email address") from None
    limit_requests(db, "contact-edit", f"{request_source(request)}:{user.id}", limit=10, seconds=600)
    if not verify_password(data.password, user.password_hash):
        raise HTTPException(401, "Your password is incorrect")
    try:
        updated = db.update(User, {"_id": user.id, "email": user.email, "email_verified_at": None},
                            {"email": value, "email_code": None})
    except DuplicateKeyError:
        raise HTTPException(409, "Email is already registered") from None
    if not updated:
        raise HTTPException(409, "Verification has changed. Refresh the page and try again.")
    return user_dict(updated, db)
