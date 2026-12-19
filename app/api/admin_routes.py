from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
import bcrypt
import os

from app.db.database import get_db
from app.models.models import (
    User,
    ChatSession,
    PitchingSession,
    SystemSetting,
    UserActivity,
)
from app.schemas.schemas import (
    AdminDashboardStats,
    UserActivityResponse,
    UserResponse,
    UserCreateAdmin,
    UserUpdateProfile,
)
from app.auth.dependencies import get_current_admin_user
from app.services.apify_service import fetch_and_store_instagram_competitions

router = APIRouter(prefix="/admin", tags=["Admin"])

ALLOWED_ROLES = {"siswa", "mahasiswa", "dosen", "admin"}


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def check_ai_runtime_status(db: Session) -> bool:
    """Cek status AI secara dinamis: toggle DB + ketersediaan API key runtime."""
    has_provider_key = bool(
        os.getenv("OPENROUTER_API_KEY")
        or os.getenv("GEMINI_API_KEY")
        or os.getenv("GROQ_API_KEY")
    )
    if not has_provider_key:
        return False

    try:
        ai_setting = (
            db.query(SystemSetting).filter(SystemSetting.key == "ai_status").first()
        )
        if ai_setting is None:
            return True
        return str(ai_setting.value).strip().lower() == "active"
    except Exception:
        return has_provider_key


@router.get("/dashboard", response_model=AdminDashboardStats)
def get_admin_dashboard(
    db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)
):
    total_users = db.query(User).count()

    try:
        total_chats = db.query(ChatSession).count()
    except Exception:
        total_chats = 0

    try:
        total_pitchings = db.query(PitchingSession).count()
    except Exception:
        total_pitchings = 0

    ai_status = check_ai_runtime_status(db)

    today = datetime.utcnow().date()
    seven_days_ago = today - timedelta(days=6)

    weekly_stats = []
    for i in range(7):
        current_day = seven_days_ago + timedelta(days=i)
        next_day = current_day + timedelta(days=1)

        try:
            chat_count = (
                db.query(ChatSession)
                .filter(
                    ChatSession.created_at >= current_day,
                    ChatSession.created_at < next_day,
                )
                .count()
            )
            pitch_count = (
                db.query(PitchingSession)
                .filter(
                    PitchingSession.created_at >= current_day,
                    PitchingSession.created_at < next_day,
                )
                .count()
            )
        except Exception:
            chat_count = 0
            pitch_count = 0

        weekly_stats.append(
            {
                "date": current_day.strftime("%Y-%m-%d"),
                "day": current_day.strftime("%a"),
                "total_usage": chat_count + pitch_count,
            }
        )

    return {
        "total_users": total_users,
        "total_chat_sessions": total_chats,
        "total_pitching_simulations": total_pitchings,
        "ai_status": ai_status,
        "weekly_usage_volume": weekly_stats,
    }


@router.get("/activities", response_model=list[UserActivityResponse])
def get_recent_activities(
    db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)
):
    try:
        activities = (
            db.query(UserActivity)
            .order_by(UserActivity.created_at.desc())
            .limit(15)
            .all()
        )
        return [
            {
                "id": act.id,
                "user_name": act.user.name if act.user else "Unknown",
                "user_email": act.user.email if act.user else "Unknown",
                "activity_type": act.activity_type,
                "description": act.description,
                "created_at": act.created_at,
            }
            for act in activities
        ]
    except Exception:
        return []


@router.post("/toggle-ai-status")
def toggle_ai_status(
    status: bool,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin_user),
):
    ai_setting = (
        db.query(SystemSetting).filter(SystemSetting.key == "ai_status").first()
    )
    if not ai_setting:
        ai_setting = SystemSetting(
            key="ai_status", value="active" if status else "inactive"
        )
        db.add(ai_setting)
    else:
        ai_setting.value = "active" if status else "inactive"
    db.commit()
    return {
        "message": "Status AI berhasil diperbarui",
        "status": check_ai_runtime_status(db),
    }


@router.get("/users", response_model=list[UserResponse])
def get_all_users(
    db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)
):
    return db.query(User).order_by(User.id.desc()).all()


@router.post("/users", response_model=UserResponse)
def create_user_by_admin(
    user_data: UserCreateAdmin,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin_user),
):
    email_clean = user_data.email.strip().lower()
    existing_user = db.query(User).filter(User.email == email_clean).first()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email sudah terdaftar di sistem.",
        )

    role_clean = (user_data.role or "siswa").strip().lower()
    if role_clean not in ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Role harus salah satu dari: siswa, mahasiswa, dosen, admin.",
        )

    hashed_pw = hash_password(user_data.password)
    new_user = User(
        name=user_data.name,
        email=email_clean,
        password=hashed_pw,
        role=role_clean,
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    activity = UserActivity(
        user_id=admin.id,
        activity_type="Kelola User",
        description=f"Admin menambahkan user baru: {new_user.email} ({new_user.role})",
    )
    db.add(activity)
    db.commit()

    return new_user


@router.delete("/users/{user_id}")
def delete_user_by_admin(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin_user),
):
    user_to_delete = db.query(User).filter(User.id == user_id).first()
    if not user_to_delete:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User tidak ditemukan.",
        )

    if user_to_delete.id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Anda tidak dapat menghapus akun Anda sendiri.",
        )

    user_email = user_to_delete.email
    db.delete(user_to_delete)
    db.commit()

    activity = UserActivity(
        user_id=admin.id,
        activity_type="Kelola User",
        description=f"Admin menghapus user: {user_email}",
    )
    db.add(activity)
    db.commit()

    return {"message": f"User {user_email} berhasil dihapus dari database."}


@router.get("/profile", response_model=UserResponse)
def get_admin_profile(admin: User = Depends(get_current_admin_user)):
    return admin


@router.put("/profile", response_model=UserResponse)
def update_admin_profile(
    profile_data: UserUpdateProfile,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin_user),
):
    if profile_data.name is not None:
        admin.name = profile_data.name
    if profile_data.nim is not None:
        admin.nim = profile_data.nim
    if profile_data.faculty is not None:
        admin.faculty = profile_data.faculty
    if profile_data.major is not None:
        admin.major = profile_data.major
    if profile_data.phone is not None:
        admin.phone = profile_data.phone

    if profile_data.email and profile_data.email != admin.email:
        existing_email = db.query(User).filter(User.email == profile_data.email).first()
        if existing_email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email sudah digunakan oleh akun lain.",
            )
        admin.email = profile_data.email

    if profile_data.password:
        admin.password = hash_password(profile_data.password)

    db.commit()
    db.refresh(admin)

    activity = UserActivity(
        user_id=admin.id,
        activity_type="Profil Admin",
        description="Admin memperbarui informasi profil akun.",
    )
    db.add(activity)
    db.commit()

    return admin


@router.get("/ai-history")
def get_all_ai_history(
    db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)
):
    chat_logs = db.query(ChatSession).order_by(ChatSession.created_at.desc()).all()
    pitch_logs = (
        db.query(PitchingSession).order_by(PitchingSession.created_at.desc()).all()
    )

    history = []

    for c in chat_logs:
        history.append(
            {
                "id": f"chat-{c.id}",
                "user_name": c.user.name if c.user else "Unknown",
                "user_email": c.user.email if c.user else "Unknown",
                "feature": "Tanya AI",
                "prompt_or_mode": c.prompt,
                "response_summary": (
                    c.response[:150] + "..." if len(c.response) > 150 else c.response
                ),
                "file_path": c.uploaded_file_path,
                "created_at": c.created_at,
            }
        )

    for p in pitch_logs:
        history.append(
            {
                "id": f"pitch-{p.id}",
                "user_name": p.user.name if p.user else "Unknown",
                "user_email": p.user.email if p.user else "Unknown",
                "feature": "Simulasi Pitching",
                "prompt_or_mode": f"Mode: {p.mode}",
                "response_summary": (
                    p.ai_feedback[:150] + "..."
                    if p.ai_feedback and len(p.ai_feedback) > 150
                    else (p.ai_feedback or "Belum ada umpan balik")
                ),
                "file_path": p.proposal_path,
                "created_at": p.created_at,
            }
        )

    history.sort(key=lambda x: x["created_at"], reverse=True)
    return history


@router.post("/sync-competitions")
async def sync_competitions_data(
    db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)
):
    await fetch_and_store_instagram_competitions(db)

    activity = UserActivity(
        user_id=admin.id,
        activity_type="Info Lomba IG",
        description="Admin triggered automatic competition data update",
    )
    db.add(activity)
    db.commit()

    return {"message": "Pembaruan data lomba dari Instagram berhasil dijalankan!"}
