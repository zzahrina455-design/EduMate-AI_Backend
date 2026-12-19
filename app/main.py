from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.db.database import engine, Base
from app.models.models import User
from app.auth.routes import router as auth_router
from app.api.admin_routes import router as admin_router
from app.api.student_routes import router as student_router
from app.api.student_chat_routes import router as student_chat_router

try:
    from app.api.practice_routes import router as practice_router
except Exception as e:
    practice_router = None
    print(f"Warning: practice_router skipped/failed: {e}")

# =========================
# INISIALISASI DATABASE
# =========================
try:
    Base.metadata.create_all(bind=engine)
except Exception as e:
    print(f"Warning: create_all skipped/failed: {e}")

# =========================
# INISIALISASI APLIKASI
# =========================
app = FastAPI(title="EduMate AI API")

# =========================
# MIDDLEWARE (CORS)
# =========================
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://edumateai1.vercel.app",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# =========================
# REGISTRASI ROUTER
# =========================
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(student_router)
app.include_router(student_chat_router)

if practice_router is not None:
    app.include_router(practice_router, prefix="/api")


# =========================
# ROOT & UTILITY ENDPOINTS
# =========================
@app.get("/")
def root():
    return {"message": "EduMate AI Backend is running smoothly!"}


@app.get("/test-db")
def test_db():
    with engine.connect() as connection:
        result = connection.execute(text("SELECT 1"))
        return {"database": "connected", "result": result.scalar()}
