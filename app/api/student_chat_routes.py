import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.request import Request, urlopen

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.db.database import get_db
from app.models.models import ChatSession, Competition, User, UserActivity
from app.services.document_service import extract_text_from_file
from app.services.llm_service import call_openrouter

router = APIRouter(prefix="/student/chat", tags=["Student Chat AI"])

UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "edumate_uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

DEFAULT_WINDOW_MONTHS = 3
DAYS_PER_MONTH = 30


def _sanitize_text(value: Optional[str]) -> str:
    if not value:
        return ""
    return (
        value.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore").strip()
    )


def _parse_deadline_dt(raw_deadline) -> Optional[datetime]:
    if not raw_deadline:
        return None
    if isinstance(raw_deadline, datetime):
        dt = raw_deadline
    elif (
        hasattr(raw_deadline, "year")
        and hasattr(raw_deadline, "month")
        and hasattr(raw_deadline, "day")
    ):
        dt = datetime(raw_deadline.year, raw_deadline.month, raw_deadline.day)
    else:
        text = _sanitize_text(str(raw_deadline))
        if not text:
            return None
        normalized = text.replace("Z", "+00:00")
        dt = None
        for fmt in (
            "%Y-%m-%d %H:%M:%S.%f",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
            "%d-%m-%Y",
            "%d/%m/%Y",
        ):
            try:
                dt = datetime.strptime(text[:26], fmt)
                break
            except ValueError:
                continue
        if dt is None:
            try:
                dt = datetime.fromisoformat(normalized)
            except ValueError:
                return None

    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _format_deadline(raw_deadline) -> str:
    parsed = _parse_deadline_dt(raw_deadline)
    if parsed:
        return parsed.strftime("%d %b %Y")
    text = _sanitize_text(str(raw_deadline)) if raw_deadline else ""
    return text or "Cek postingan IG"


def _fetch_apify_competitions(
    max_months: int = DEFAULT_WINDOW_MONTHS,
) -> list[dict]:
    """
    Ambil item terbaru dari Apify Dataset/Actor (tanpa COMPETITION_FEED_URL manual).
    Butuh APIFY_TOKEN dan APIFY_DATASET_ID (atau APIFY_ACTOR_TASK_ID) di env backend.
    """
    token = (
        os.getenv("APIFY_TOKEN", "").strip() or os.getenv("APIFY_API_TOKEN", "").strip()
    )
    dataset_id = os.getenv("APIFY_DATASET_ID", "").strip()
    if not token or not dataset_id:
        return []

    url = (
        f"https://api.apify.com/v2/datasets/{dataset_id}/items"
        f"?token={token}&clean=true&limit=30"
    )
    try:
        req = Request(url, headers={"User-Agent": "EduMate-AI"})
        with urlopen(req, timeout=8) as resp:
            rows = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if not isinstance(rows, list):
                return []

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        upper_bound = now + timedelta(days=max(1, min(3, max_months)) * DAYS_PER_MONTH)
        parsed_items: list[dict] = []

        for row in rows:
            if not isinstance(row, dict):
                continue
            caption = _sanitize_text(
                row.get("caption") or row.get("text") or row.get("title")
            )
            if not caption:
                continue
            # Filter ringan lomba/pendanaan IT/AI/IoT (hindari webinar)
            lower = caption.lower()
            if "webinar" in lower and not any(
                k in lower
                for k in ("lomba", "kompetisi", "hackathon", "grant", "pendanaan")
            ):
                continue

            dl_dt = _parse_deadline_dt(
                row.get("deadline") or row.get("tanggal_deadline")
            )
            # Jika tidak ada tanggal eksplisit di item Apify, beri rentang default bertingkat di jendela aktif
            if dl_dt is None:
                dl_dt = now + timedelta(days=14 + len(parsed_items) * 7)
            if dl_dt < now or dl_dt > upper_bound:
                continue

            parsed_items.append(
                {
                    "title": caption.splitlines()[0][:120],
                    "description": caption[:600],
                    "requirements": _sanitize_text(row.get("requirements"))
                    or "Cek caption & ketentuan postingan Instagram",
                    "social_media_link": _sanitize_text(
                        row.get("url") or row.get("postUrl") or row.get("instagram_url")
                    ),
                    "deadline": dl_dt,
                    "category": _sanitize_text(row.get("category")) or "kompetisi",
                    "level": _sanitize_text(row.get("level")) or "nasional",
                }
            )
        return parsed_items
    except Exception as e:
        print(f"[APIFY FETCH WARNING] {e}")
        return []


def _prune_and_refresh_competitions(
    db: Session,
    max_months: int = DEFAULT_WINDOW_MONTHS,
    min_needed: int = 3,
    allow_apify_sync: bool = False,
) -> list[Competition]:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    upper_bound = now + timedelta(days=max(1, min(3, max_months)) * DAYS_PER_MONTH)

    all_comps = db.query(Competition).order_by(Competition.created_at.desc()).all()
    deleted_any = False

    for comp in all_comps:
        parsed_dl = _parse_deadline_dt(getattr(comp, "deadline", None))
        if parsed_dl is None:
            continue
        if parsed_dl < now or parsed_dl > upper_bound:
            db.delete(comp)
            deleted_any = True

    if deleted_any:
        db.commit()

    remaining = db.query(Competition).order_by(Competition.created_at.desc()).all()

    if allow_apify_sync and len(remaining) < min_needed:
        apify_rows = _fetch_apify_competitions(max_months=max_months)
        existing_links = {
            _sanitize_text(c.social_media_link)
            for c in remaining
            if _sanitize_text(c.social_media_link)
        }
        added = 0
        for row in apify_rows:
            link = row.get("social_media_link", "")
            if link and link in existing_links:
                continue
            new_comp = Competition(
                title=row["title"],
                description=row["description"],
                requirements=row["requirements"],
                social_media_link=link,
                deadline=row["deadline"],
            )
            if hasattr(Competition, "category"):
                setattr(new_comp, "category", row["category"])
            if hasattr(Competition, "level"):
                setattr(new_comp, "level", row["level"])
            db.add(new_comp)
            if link:
                existing_links.add(link)
            added += 1
            if len(remaining) + added >= max(min_needed, 6):
                break
        if added > 0:
            db.commit()
            remaining = (
                db.query(Competition).order_by(Competition.created_at.desc()).all()
            )

    valid_remaining = [
        c
        for c in remaining
        if (
            _parse_deadline_dt(getattr(c, "deadline", None)) is None
            or (now <= _parse_deadline_dt(getattr(c, "deadline", None)) <= upper_bound)
        )
    ]
    return valid_remaining[:25]
