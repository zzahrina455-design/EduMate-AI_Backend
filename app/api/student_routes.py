from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from datetime import datetime, timedelta, timezone

from app.db.database import get_db
from app.models.models import User, Competition
from app.schemas import schemas
from app.auth.dependencies import get_current_user
from app.services.apify_service import fetch_and_store_instagram_competitions

router = APIRouter(prefix="/student", tags=["Student"])


@router.get("/profile", response_model=schemas.UserProfileResponse)
async def get_profile(current_user: User = Depends(get_current_user)):
    """Mengambil data profil mahasiswa yang sedang login."""
    return current_user


@router.put("/profile", response_model=schemas.UserProfileResponse)
async def update_profile(
    profile_update: schemas.UserProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Memperbarui data profil mahasiswa yang sedang login."""
    if profile_update.name is not None:
        current_user.name = profile_update.name
    if profile_update.nim is not None:
        current_user.nim = profile_update.nim
    if profile_update.faculty is not None:
        current_user.faculty = profile_update.faculty
    if profile_update.major is not None:
        current_user.major = profile_update.major
    if profile_update.phone is not None:
        current_user.phone = profile_update.phone

    db.commit()
    db.refresh(current_user)
    return current_user


@router.get("/competitions")
async def get_competitions(db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    max_deadline = now + timedelta(days=90)

    competitions = (
        db.query(Competition)
        .filter(Competition.deadline >= now, Competition.deadline <= max_deadline)
        .order_by(Competition.deadline.asc())
        .all()
    )

    if not competitions:
        try:
            await fetch_and_store_instagram_competitions(db, force_refresh=False)
            competitions = (
                db.query(Competition)
                .filter(
                    Competition.deadline >= now, Competition.deadline <= max_deadline
                )
                .order_by(Competition.deadline.asc())
                .all()
            )
        except Exception as e:
            print(f"[AUTO-APIFY ERROR] Gagal menarik data otomatis: {e}")

    return competitions


@router.post("/competitions/reload")
async def reload_competitions_daily(
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Memperbarui lomba di database setiap kali tombol reload ditekan di beranda
    (tanpa batas/cache harian).
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    max_deadline = now + timedelta(days=90)

    result = await fetch_and_store_instagram_competitions(db, force_refresh=False)
    competitions = (
        db.query(Competition)
        .filter(Competition.deadline >= now, Competition.deadline <= max_deadline)
        .order_by(Competition.deadline.asc())
        .all()
    )
    return {
        "refreshed": True,
        "sync_result": result,
        "competitions": competitions,
    }
