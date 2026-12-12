from ..db import MongoStore
from ..models import DoctorProfile, Slot, User
from ..security import contact_verification_required


def doctor_is_visible(profile: DoctorProfile, user: User) -> bool:
    return (user.role == "doctor" and not user.suspended_at and
            (not profile.hide_until_contacts_verified or not contact_verification_required(user)))


def visible_doctor_user(db: MongoStore, profile: DoctorProfile) -> User | None:
    user = db.get(User, profile.user_id)
    return user if user and doctor_is_visible(profile, user) else None


def review_summaries(db: MongoStore, doctor_ids: list[int]) -> dict[int, tuple[float, int]]:
    rows = db.database.reviews.aggregate([
        {"$match": {"doctor_id": {"$in": doctor_ids}}},
        {"$group": {"_id": "$doctor_id", "average": {"$avg": "$rating"}, "count": {"$sum": 1}}},
    ], **db._options())
    return {row["_id"]: (round(row["average"], 1), row["count"]) for row in rows}


def doctor_dict(db: MongoStore, profile: DoctorProfile, user: User | None = None, *,
                review_summary: tuple[float | None, int] | None = None) -> dict:
    user = user or db.get(User, profile.user_id)
    if review_summary is None:
        review_summary = review_summaries(db, [profile.user_id]).get(profile.user_id, (None, 0))
    rating, review_count = review_summary
    return {
        "id": profile.user_id, "full_name": user.full_name, "council": profile.council,
        "registration_number": profile.registration_number, "qualifications": profile.qualifications,
        "specialty": profile.specialty, "experience_years": profile.experience_years,
        "clinic_name": profile.clinic_name, "clinic_address": profile.clinic_address,
        "city": profile.city, "bio": profile.bio,
        "clinic_fee_rupees": profile.clinic_fee_paise // 100,
        "online_fee_rupees": profile.online_fee_paise // 100,
        "verification_status": profile.verification_status,
        "verification_method": profile.verification_method,
        "rating": rating, "review_count": review_count,
    }


def slot_dict(slot: Slot) -> dict:
    return {"id": slot.id, "doctor_id": slot.doctor_id, "mode": slot.mode,
            "start_at": slot.start_at, "end_at": slot.end_at, "status": slot.status}
