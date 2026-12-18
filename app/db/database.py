import os
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

load_dotenv()

raw_database_url = os.getenv("DATABASE_URL", "").strip()
if not raw_database_url:
    raise RuntimeError("DATABASE_URL belum diatur di .env atau Environment Variables")

# Normalisasi jika ada URL berawalan postgres://
DATABASE_URL = raw_database_url.replace("postgres://", "postgresql://", 1)

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,  # Cek koneksi sebelum dipakai agar tidak gagal setelah Neon idle
    pool_recycle=300,  # Refresh koneksi berkala
    pool_size=5,
    max_overflow=10,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
