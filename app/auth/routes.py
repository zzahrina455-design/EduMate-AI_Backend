from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
import bcrypt
from datetime import datetime, timedelta, timezone
from jose import jwt

from app.db.database import get_db
from app.models.models import User
from app.schemas.schemas import UserRegister, UserLogin

router = APIRouter(prefix="/auth", tags=["Authentication"])

SECRET_KEY = "super_secret_key_edumate_ai_2026"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60

CAMPUS_DOMAINS = (".ac.id", ".edu")


def is_campus_email(email: str) -> bool:
    email_clean = email.strip().lower()
    if "@" not in email_clean:
        return False
    domain = email_clean.split("@", 1)[1]
    return any(domain.endswith(ext) for ext in CAMPUS_DOMAINS)


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt()
    hashed = bcrypt.hashpw(password.encode("utf-8"), salt)
    return hashed.decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return bcrypt.checkpw(
        plain_password.encode("utf-8"), hashed_password.encode("utf-8")
    )


def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


@router.post("/register")
def register(user_data: UserRegister, db: Session = Depends(get_db)):
    email_clean = user_data.email.strip().lower()
    existing_user = db.query(User).filter(User.email == email_clean).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="Email sudah terdaftar.")

    requested_role = (getattr(user_data, "role", "") or "").strip().lower()

    if email_clean == "admin@edumate_ai.id":
        assigned_role = "admin"
    elif is_campus_email(email_clean):
        assigned_role = "dosen" if requested_role == "dosen" else "mahasiswa"
    else:
        assigned_role = "siswa"

    hashed_pw = hash_password(user_data.password)

    new_user = User(
        name=user_data.name,
        email=email_clean,
        password=hashed_pw,
        role=assigned_role,
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    return {
        "message": "Registrasi berhasil",
        "user": {
            "id": new_user.id,
            "name": new_user.name,
            "email": new_user.email,
            "role": new_user.role,
        },
    }


@router.post("/login")
def login(user_data: UserLogin, db: Session = Depends(get_db)):
    email_clean = user_data.email.strip().lower()
    user = db.query(User).filter(User.email == email_clean).first()

    if not user or not verify_password(user_data.password, user.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email atau password salah.",
        )

    role_normalized = (user.role or "siswa").strip().lower()
    token = create_access_token({"sub": user.email, "role": role_normalized})

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": role_normalized,
        },
    }
