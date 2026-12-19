import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.request import Request, urlopen

from apify_client import ApifyClient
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
from app.services.apify_service import (
    calculate_match_probability,
    clean_text,
    extract_deadline_from_caption,
    extract_deadline_from_image_urls,
    extract_image_urls,
)
from app.services.document_service import extract_text_from_file
from app.services.llm_service import call_openrouter

router = APIRouter(prefix="/student/chat", tags=["Student Chat AI"])

UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "edumate_uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

# Batas deadline maksimal 30 hari dari hari ini (WIB)
MAX_DEADLINE_DAYS = 30
WIB_OFFSET = timedelta(hours=7)
PENDING_LOW_PREFIX = "__PENDING_LOW_MATCH__:"

ALLOWED_CHAT_DOC_EXTENSIONS = {".pdf", ".doc", ".docx", ".txt", ".md"}
BLOCKED_CHAT_IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".bmp",
    ".heic",
    ".heif",
}

MONTH_MAP = {
    "jan": 1,
    "januari": 1,
    "january": 1,
    "feb": 2,
    "februari": 2,
    "february": 2,
    "mar": 3,
    "maret": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "mei": 5,
    "may": 5,
    "jun": 6,
    "juni": 6,
    "june": 6,
    "jul": 7,
    "juli": 7,
    "july": 7,
    "agu": 8,
    "ags": 8,
    "agustus": 8,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "okt": 10,
    "oktober": 10,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "des": 12,
    "desember": 12,
    "dec": 12,
    "december": 12,
}

COMPETITION_KEYWORDS = (
    "lomba",
    "kompetisi",
    "competition",
    "hackathon",
    "contest",
    "pendanaan",
    "grant",
    "hibah",
    "funding",
    "inkubasi",
    "olivia",
    "gemastik",
    "pkm",
    "wibawa",
    "pimnas",
    "lkti",
    "kti",
    "paper",
    "ctf",
    "olimpiade",
    "olympiad",
    "call for paper",
    "call for proposal",
    "pitch",
    "startup",
)

REJECT_KEYWORDS = (
    "webinar",
    "seminar",
    "workshop",
    "bootcamp",
    "talkshow",
    "talk show",
    "pelatihan",
    "training",
    "kelas online",
    "kursus",
    "course",
    "sosialisasi",
    "podcast",
    "live ig",
    "live instagram",
    "sharing session",
    "diskusi publik",
    "bedah buku",
    "open recruitment",
)

MAHASISWA_KEYWORDS = (
    "mahasiswa",
    "mahasiswi",
    "perguruan tinggi",
    "universitas",
    "kampus",
    "politeknik",
    "d3",
    "d4",
    "s1",
    "undergraduate",
    "gemastik",
    "pkm",
    "pimnas",
    "olivia",
    "wibawa",
    "ptn",
    "pts",
)

SISWA_KEYWORDS = (
    "siswa",
    "pelajar",
    "sma",
    "smk",
    "ma ",
    "slta",
    "smp",
    "mts",
    "high school",
    "senior high",
    "junior high",
    "osn",
    "fls2n",
)


def _sanitize_text(value: Optional[str]) -> str:
    if not value:
        return ""
    return (
        value.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore").strip()
    )


def _validate_upload_not_image(file: UploadFile) -> str:
    ext = os.path.splitext(file.filename or "")[1].lower()
    content_type = (file.content_type or "").lower()

    if content_type.startswith("image/") or ext in BLOCKED_CHAT_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Pengunggahan foto/gambar tidak didukung. "
                "Silakan kirim teks, dokumen PDF/Word, atau tautan GitHub."
            ),
        )
    if ext not in ALLOWED_CHAT_DOC_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Format berkas tidak didukung. "
                "Hanya dokumen .pdf, .doc, .docx, .txt, atau .md."
            ),
        )
    return ext


def _now_wib_naive() -> datetime:
    return (datetime.now(timezone.utc) + WIB_OFFSET).replace(tzinfo=None)


def _get_user_audience(user: User) -> str:
    email = _sanitize_text(getattr(user, "email", "")).lower()
    if "@" not in email:
        return "siswa"
    domain = email.split("@", 1)[1]
    if (
        domain.endswith(".ac.id")
        or domain.endswith(".edu")
        or ".ac." in domain
        or ".edu." in domain
        or "student." in domain
        or "mail.uns.ac.id" in domain
    ):
        return "mahasiswa"
    return "siswa"


def _detect_competition_audience(text: str, explicit_level: str = "") -> str:
    combined = f"{text} {explicit_level}".lower()
    is_mhs = any(k in combined for k in MAHASISWA_KEYWORDS)
    is_siswa = any(k in combined for k in SISWA_KEYWORDS)

    if is_mhs and not is_siswa:
        return "mahasiswa"
    if is_siswa and not is_mhs:
        return "siswa"
    return "umum"


def _is_valid_competition(caption: str) -> bool:
    lower = caption.lower()
    has_comp = any(k in lower for k in COMPETITION_KEYWORDS)
    has_reject = any(k in lower for k in REJECT_KEYWORDS)

    if not has_comp:
        return False
    if has_reject and not any(
        strong in lower
        for strong in (
            "pendaftaran lomba",
            "daftar lomba",
            "juara",
            "total hadiah",
            "prize pool",
            "hibah",
            "pendanaan",
            "olivia",
            "gemastik",
            "pkm",
            "pimnas",
            "wibawa",
            "hackathon",
        )
    ):
        return False
    return True


def _extract_deadline_from_caption(caption: str) -> Optional[datetime]:
    """
    Ekstrak tanggal deadline asli dari caption IG.
    Mengutamakan baris deadline/pendaftaran dan mengabaikan baris event/pengumuman.
    """
    text = _sanitize_text(caption)
    if not text:
        return None

    month_pattern = "|".join(MONTH_MAP.keys())
    regex_text_date = re.compile(
        rf"\b(\d{{1,2}})\s+({month_pattern})\.?\s+(\d{{4}})\b",
        re.IGNORECASE,
    )
    regex_iso = re.compile(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b")
    regex_dmy = re.compile(r"\b(\d{1,2})[-/](\d{1,2})[-/](\d{4})\b")

    ignore_tokens = (
        "pelaksanaan",
        "pengumuman",
        "juara",
        "awarding",
        "technical meeting",
        "tm ",
        "webinar",
        "seminar",
        "grand final",
    )
    priority_tokens = (
        "deadline",
        "dl",
        "tutup",
        "close",
        "batas akhir",
        "batas pendaftaran",
        "registrasi",
        "pendaftaran",
        "submission",
        "submit",
        "s.d",
        "sd",
    )

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    priority_lines = [
        ln
        for ln in lines
        if any(k in ln.lower() for k in priority_tokens)
        and not any(ig in ln.lower() for ig in ignore_tokens)
    ]
    fallback_lines = [
        ln for ln in lines if not any(ig in ln.lower() for ig in ignore_tokens)
    ]

    for pool in (priority_lines, fallback_lines):
        for line in pool:
            m = regex_text_date.search(line)
            if m:
                day, mon_str, year = (
                    int(m.group(1)),
                    m.group(2).lower(),
                    int(m.group(3)),
                )
                mon = MONTH_MAP.get(mon_str)
                if mon:
                    try:
                        return datetime(year, mon, day, 23, 59, 59)
                    except ValueError:
                        pass

            m = regex_iso.search(line)
            if m:
                year, mon, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
                try:
                    return datetime(year, mon, day, 23, 59, 59)
                except ValueError:
                    pass

            m = regex_dmy.search(line)
            if m:
                day, mon, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
                try:
                    return datetime(year, mon, day, 23, 59, 59)
                except ValueError:
                    pass

    return None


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
        dt = datetime(
            raw_deadline.year, raw_deadline.month, raw_deadline.day, 23, 59, 59
        )
    else:
        text = _sanitize_text(str(raw_deadline))
        if not text:
            return None
        extracted = _extract_deadline_from_caption(text)
        if extracted:
            return extracted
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
        dt = (dt.astimezone(timezone.utc) + WIB_OFFSET).replace(tzinfo=None)
    return dt


def _is_deadline_in_window(
    raw_deadline, max_days: int = MAX_DEADLINE_DAYS
) -> tuple[bool, Optional[datetime]]:
    """
    Validasi ketat: deadline WAJIB terbaca dan berada dalam [hari_ini_WIB, hari_ini_WIB + max_days].
    """
    dt = _parse_deadline_dt(raw_deadline)
    if dt is None:
        return False, None

    now = _now_wib_naive()
    start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    upper_bound = start_of_today + timedelta(
        days=max_days, hours=23, minutes=59, seconds=59
    )

    if dt < start_of_today or dt > upper_bound:
        return False, dt
    return True, dt


def _format_deadline(raw_deadline) -> str:
    parsed = _parse_deadline_dt(raw_deadline)
    if parsed:
        return parsed.strftime("%d %b %Y")
    text = _sanitize_text(str(raw_deadline)) if raw_deadline else ""
    return text or "Tidak valid"


def _fetch_apify_competitions() -> list[dict]:
    token = (
        os.getenv("APIFY_TOKEN", "").strip()
        or os.getenv("APIFY_API_TOKEN", "").strip()
        or os.getenv("APIFY_API_KEY", "").strip()
    )
    dataset_id = os.getenv("APIFY_DATASET_ID", "").strip()
    if not token or not dataset_id:
        return []

    url = (
        f"https://api.apify.com/v2/datasets/{dataset_id}/items"
        f"?token={token}&clean=true&limit=50"
    )
    try:
        req = Request(url, headers={"User-Agent": "EduMate-AI"})
        with urlopen(req, timeout=8) as resp:
            rows = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if not isinstance(rows, list):
                return []

        parsed_items: list[dict] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            caption = _sanitize_text(
                row.get("caption") or row.get("text") or row.get("title")
            )
            if not caption or not _is_valid_competition(caption):
                continue

            dl_dt = _extract_deadline_from_caption(caption)
            if dl_dt is None:
                dl_dt = _parse_deadline_dt(
                    row.get("deadline") or row.get("tanggal_deadline")
                )

            deadline_ok, valid_dt = _is_deadline_in_window(dl_dt, MAX_DEADLINE_DAYS)
            if not deadline_ok or valid_dt is None:
                continue

            audience = _detect_competition_audience(
                caption, _sanitize_text(row.get("target_audience") or "")
            )
            title = caption.splitlines()[0][:120]

            parsed_items.append(
                {
                    "title": title,
                    "description": f"[AUDIENS: {audience}] " + caption[:600],
                    "requirements": _sanitize_text(row.get("requirements"))
                    or f"Terbuka untuk {audience}. Cek ketentuan lengkap pada postingan Instagram.",
                    "social_media_link": _sanitize_text(
                        row.get("url") or row.get("postUrl") or row.get("instagram_url")
                    ),
                    "deadline": valid_dt,
                    "category": (
                        "pendanaan"
                        if any(
                            k in caption.lower()
                            for k in ("pendanaan", "grant", "hibah", "funding")
                        )
                        else "kompetisi"
                    ),
                    "level": (
                        "internasional"
                        if "internasional" in caption.lower()
                        or "international" in caption.lower()
                        else "nasional"
                    ),
                }
            )
        return parsed_items
    except Exception as e:
        print(f"[APIFY FETCH WARNING] {e}")
        return []


def _live_search_instagram_competitions(
    prompt_text: str,
    audience: str,
    max_days: int = MAX_DEADLINE_DAYS,
    results_limit: int = 25,
) -> list[dict]:
    """
    Fallback live search ke Instagram via Apify saat kandidat DB tidak ada/tidak cocok.
    Mengembalikan kandidat terformat (tidak mengarang deadline).
    """
    apify_key = (
        os.getenv("APIFY_API_KEY")
        or os.getenv("APIFY_TOKEN")
        or os.getenv("APIFY_API_TOKEN")
        or ""
    ).strip()
    if not apify_key:
        return []

    now_utc = datetime.now(timezone.utc)
    max_dl_utc = now_utc + timedelta(days=max_days)

    query_slug = re.sub(r"[^a-z0-9]+", "", prompt_text.lower())[:24]
    tags = [
        "https://www.instagram.com/explore/tags/lombamahasiswa/",
        "https://www.instagram.com/explore/tags/hackathonindonesia/",
        "https://www.instagram.com/explore/tags/lombait/",
    ]
    if audience == "siswa":
        tags.insert(0, "https://www.instagram.com/explore/tags/lombasma/")
    if query_slug and len(query_slug) >= 4:
        tags.insert(0, f"https://www.instagram.com/explore/tags/{query_slug}/")

    try:
        client = ApifyClient(apify_key)
        run = client.actor("apify/instagram-scraper").call(
            run_input={
                "directUrls": tags[:4],
                "resultsLimit": results_limit,
            }
        )
        dataset_id = (
            getattr(run, "default_dataset_id", None)
            or getattr(run, "defaultDatasetId", None)
            or (
                run.get("default_dataset_id") or run.get("defaultDatasetId")
                if isinstance(run, dict)
                else None
            )
        )
        if not dataset_id:
            return []

        live_items: list[dict] = []
        for row in client.dataset(dataset_id).iterate_items():
            caption = clean_text(row.get("caption") or "")
            url = _sanitize_text(row.get("url") or "")
            if not caption or not url or not _is_valid_competition(caption):
                continue

            prob = calculate_match_probability(caption)
            if prob <= 50:
                continue

            dl = extract_deadline_from_caption(caption, now_utc)
            if dl is None:
                dl = extract_deadline_from_image_urls(extract_image_urls(row), now_utc)
            if dl is None:
                continue

            dl_utc = dl if dl.tzinfo else dl.replace(tzinfo=timezone.utc)
            if not (now_utc <= dl_utc <= max_dl_utc):
                continue

            comp_aud = _detect_competition_audience(caption)
            if comp_aud not in (audience, "umum"):
                continue

            temp_id = "ig-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
            title = caption.splitlines()[0][:120]
            live_items.append(
                {
                    "id": temp_id,
                    "title": title,
                    "description": caption[:600],
                    "requirements": (
                        f"Sumber live Instagram (estimasi {prob}%). "
                        "Cek detail persyaratan pada postingan."
                    ),
                    "social_media_link": url,
                    "deadline": dl_utc.replace(tzinfo=None),
                    "category": (
                        "pendanaan"
                        if any(
                            k in caption.lower()
                            for k in ("pendanaan", "grant", "hibah", "funding")
                        )
                        else "kompetisi"
                    ),
                    "level": (
                        "internasional"
                        if "internasional" in caption.lower()
                        or "international" in caption.lower()
                        else "nasional"
                    ),
                }
            )
        return live_items[:15]
    except Exception as err:
        print(f"[LIVE IG SEARCH WARNING] {err}")
        return []


def _upsert_live_competitions(db: Session, live_items: list[dict]) -> None:
    """Upsert kandidat live Instagram ke tabel Competition tanpa menghapus data aktif lain."""
    for item in live_items:
        url = _sanitize_text(item.get("social_media_link"))
        if not url:
            continue
        try:
            existing = (
                db.query(Competition)
                .filter(Competition.social_media_link == url)
                .first()
            )
            if existing:
                existing.title = item["title"]
                existing.description = item["description"]
                existing.requirements = item["requirements"]
                existing.deadline = item["deadline"]
            else:
                new_comp = Competition(
                    title=item["title"],
                    description=item["description"],
                    requirements=item["requirements"],
                    social_media_link=url,
                    deadline=item["deadline"],
                )
                if hasattr(Competition, "category"):
                    setattr(new_comp, "category", item["category"])
                if hasattr(Competition, "level"):
                    setattr(new_comp, "level", item["level"])
                db.add(new_comp)
            db.commit()
        except Exception as err:
            db.rollback()
            print(f"[LIVE IG UPSERT WARNING] {err}")


def _prune_and_refresh_competitions(
    db: Session,
    audience: str,
    min_needed: int = 3,
    allow_apify_sync: bool = False,
) -> list[Competition]:
    """
    Hapus langsung di DB lomba yang bukan kompetisi/pendanaan atau deadlinenya
    tidak valid / sudah lewat / > 30 hari ke depan.
    """
    all_comps = db.query(Competition).order_by(Competition.created_at.desc()).all()
    deleted_any = False

    for comp in all_comps:
        full_text = f"{comp.title or ''} {comp.description or ''}"
        deadline_ok, _ = _is_deadline_in_window(
            getattr(comp, "deadline", None), MAX_DEADLINE_DAYS
        )

        if not _is_valid_competition(full_text) or not deadline_ok:
            db.delete(comp)
            deleted_any = True

    if deleted_any:
        db.commit()

    remaining = db.query(Competition).order_by(Competition.created_at.desc()).all()

    if allow_apify_sync and len(remaining) < min_needed:
        apify_rows = _fetch_apify_competitions()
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
            if len(remaining) + added >= max(min_needed, 10):
                break
        if added > 0:
            db.commit()
            remaining = (
                db.query(Competition).order_by(Competition.created_at.desc()).all()
            )

    matched: list[Competition] = []
    for c in remaining:
        deadline_ok, _ = _is_deadline_in_window(
            getattr(c, "deadline", None), MAX_DEADLINE_DAYS
        )
        if not deadline_ok:
            continue
        comp_aud = _detect_competition_audience(
            f"{c.title or ''} {c.description or ''} {c.requirements or ''}",
            _sanitize_text(getattr(c, "level", None)),
        )
        if comp_aud == audience or comp_aud == "umum":
            matched.append(c)

    return matched[:25]


def _fetch_github_summary(github_url: str) -> str:
    match = re.search(r"github\.com/([^/]+)/([^/?#]+)", github_url.strip())
    if not match:
        return ""
    owner, repo = match.group(1), match.group(2).removesuffix(".git")
    try:
        req = Request(
            f"https://api.github.com/repos/{owner}/{repo}",
            headers={"User-Agent": "EduMate-AI"},
        )
        with urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            desc = _sanitize_text(data.get("description")) or "-"
            lang = _sanitize_text(data.get("language")) or "-"
            return (
                f"\n[REPO GITHUB] {owner}/{repo} | Deskripsi: {desc} | Bahasa: {lang}\n"
            )
    except Exception:
        return f"\n[REPO GITHUB] {_sanitize_text(github_url)}\n"


def _extract_json_payload(raw_text: str) -> dict:
    text = _sanitize_text(raw_text)
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        match = re.search(r"\{[\s\S]*\}", text)
        if match:
            try:
                return json.loads(match.group(0))
            except Exception:
                pass
    return {}


def _build_fallback_recommendations(
    competitions: list[Competition],
    excluded_ids: set[str],
    limit: int = 3,
    default_score: int = 42,
) -> list[dict]:
    items = []
    for c in competitions:
        cid = str(c.id)
        if cid in excluded_ids:
            continue
        score = max(0, min(100, default_score))
        note = (
            f"Kecocokan {score}% (<= 50%) kurang relevan dengan proyek Anda; "
            "perlu penyesuaian tema dan bukti implementasi."
        )
        items.append(
            {
                "id": cid,
                "nama_lomba": _sanitize_text(c.title) or "Lomba IT",
                "kategori": _sanitize_text(getattr(c, "category", None)) or "kompetisi",
                "persyaratan": _sanitize_text(c.requirements)
                or "Sesuai ketentuan panitia",
                "tingkatan": _sanitize_text(getattr(c, "level", None)) or "nasional",
                "instagram_url": _sanitize_text(c.social_media_link),
                "deadline": _format_deadline(getattr(c, "deadline", None)),
                "kecocokan_persen": score,
                "catatan_kurang_cocok": note,
                "kekurangan_proyek": [
                    "Perlu menyesuaikan ringkasan masalah dengan tema lomba.",
                    "Dokumentasi arsitektur & uji coba masih perlu diperjelas.",
                ],
                "saran_perbaikan": [
                    "Tambahkan metrik evaluasi kuantitatif pada proposal/paper.",
                    "Sertakan demo/prototipe atau tautan kode yang dapat direproduksi.",
                ],
            }
        )
        if len(items) >= limit:
            break
    return items


def _load_pending_low_matches(db: Session, user_id: int, session_id: str) -> list[dict]:
    prev_chats = (
        db.query(ChatSession)
        .filter(
            ChatSession.user_id == user_id,
            ChatSession.session_id == session_id,
        )
        .order_by(ChatSession.created_at.desc())
        .limit(10)
        .all()
    )
    for chat in prev_chats:
        raw = chat.response or ""
        if raw.startswith(PENDING_LOW_PREFIX):
            try:
                payload = json.loads(raw[len(PENDING_LOW_PREFIX) :])
                recs = payload.get("recommendations")
                if isinstance(recs, list) and recs:
                    return recs[:3]
            except Exception:
                pass
    return []


@router.post("")
async def ask_ai_student(
    prompt: str = Form(""),
    session_id: Optional[str] = Form(None),
    excluded_ids: Optional[str] = Form("[]"),
    github_url: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    saved_file_path = None
    project_context = ""
    clean_prompt = _sanitize_text(prompt)
    clean_github = _sanitize_text(github_url)
    user_audience = _get_user_audience(current_user)
    active_session_id = (
        _sanitize_text(session_id)
        or f"sess-{current_user.id}-{int(datetime.now().timestamp())}"
    )

    try:
        excluded_set: set[str] = set()
        if excluded_ids:
            try:
                parsed_excl = json.loads(excluded_ids)
                if isinstance(parsed_excl, list):
                    excluded_set = {str(x) for x in parsed_excl if x is not None}
            except Exception:
                pass

        competitions = _prune_and_refresh_competitions(
            db, audience=user_audience, min_needed=3, allow_apify_sync=True
        )

        # Konfirmasi lanjutan: pengguna mengetik "rekomendasikan"
        if clean_prompt.lower() == "rekomendasikan":
            low_recs = _load_pending_low_matches(db, current_user.id, active_session_id)
            if not low_recs and competitions:
                low_recs = _build_fallback_recommendations(
                    competitions, excluded_set, limit=3, default_score=42
                )

            summary_text = (
                f"Berikut rekomendasi lomba khusus {user_audience} dengan kecocokan <= 50% "
                "(dianggap kurang relevan) beserta catatan ketidakcocokannya:"
                if low_recs
                else f"Belum ada kandidat lomba aktif (deadline <= 30 hari) untuk kategori {user_audience}."
            )

            new_chat = ChatSession(
                session_id=active_session_id,
                user_id=current_user.id,
                prompt=clean_prompt,
                response=json.dumps(
                    {"summary": summary_text, "recommendations": low_recs},
                    ensure_ascii=False,
                ),
                uploaded_file_path=None,
            )
            db.add(new_chat)
            db.commit()
            db.refresh(new_chat)

            return {
                "id": new_chat.id,
                "session_id": active_session_id,
                "audience": user_audience,
                "awaiting_low_match_confirmation": False,
                "prompt": new_chat.prompt,
                "response": summary_text,
                "recommendations": low_recs,
                "file_path": None,
                "created_at": new_chat.created_at,
            }

        if file and file.filename:
            file_ext = _validate_upload_not_image(file)
            filename = f"{current_user.id}_{int(datetime.now().timestamp())}{file_ext}"
            saved_file_path = os.path.join(UPLOAD_DIR, filename)

            with open(saved_file_path, "wb") as buffer:
                shutil.copyfileobj(file.file, buffer)

            try:
                extracted_text = extract_text_from_file(saved_file_path, file_ext)
            except ValueError as doc_err:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=str(doc_err),
                )
            except Exception as doc_err:
                print(f"[DOC EXTRACT WARNING] {doc_err}")
                extracted_text = ""

            clean_doc = _sanitize_text(extracted_text)
            if clean_doc:
                project_context += f"\nDOKUMEN PROJEK:\n{clean_doc[:1500]}\n"

        if clean_github:
            project_context += _fetch_github_summary(clean_github)

        comp_lookup = {str(c.id): c for c in competitions}
        comp_context = ""
        for c in competitions:
            if str(c.id) in excluded_set:
                continue
            comp_context += (
                f"- id: {c.id} | nama: {_sanitize_text(c.title)} "
                f"| kategori: {_sanitize_text(getattr(c, 'category', None)) or 'kompetisi'} "
                f"| tingkatan: {_sanitize_text(getattr(c, 'level', None)) or 'nasional'} "
                f"| deadline: {_format_deadline(getattr(c, 'deadline', None))} "
                f"| syarat: {_sanitize_text(c.requirements)} "
                f"| deskripsi: {_sanitize_text(c.description)[:200]} "
                f"| ig: {_sanitize_text(c.social_media_link)}\n"
            )

        system_prompt = (
            f"Kamu adalah EduMate AI. Pengguna saat ini adalah **{user_audience.upper()}** "
            f"(email: {current_user.email}). Nilai kecocokan proyek terhadap lomba pada daftar "
            "kandidat (0-100) secara ketat dan realistis. Skor <= 50 berarti kurang relevan.\n"
            "ATURAN:\n"
            "1. Utamakan kecocokan > 50%. Jangan menaikkan skor palsu.\n"
            "2. Jika skor <= 50, isi catatan_kurang_cocok dengan alasan ketidakcocokan.\n"
            "3. DILARANG membuat asumsi tentang isi gambar atau file yang tidak ada di teks. "
            "Jika data proyek kosong/kurang, jelaskan apa yang kurang tanpa mengarang lomba.\n"
            "4. Kembalikan HANYA JSON valid dengan format:\n"
            "{\n"
            '  "summary": "ringkasan singkat",\n'
            '  "recommendations": [\n'
            "    {\n"
            '      "id": "string",\n'
            '      "nama_lomba": "string",\n'
            '      "kategori": "pendanaan | kompetisi",\n'
            '      "persyaratan": "string",\n'
            '      "tingkatan": "nasional | internasional",\n'
            '      "instagram_url": "url postingan ig dari database",\n'
            '      "deadline": "string",\n'
            '      "kecocokan_persen": 0,\n'
            '      "catatan_kurang_cocok": "string",\n'
            '      "kekurangan_proyek": ["string"],\n'
            '      "saran_perbaikan": ["string"]\n'
            "    }\n"
            "  ]\n"
            "}"
        )

        user_payload = (
            f"Kategori Pengguna: {user_audience}\n"
            f"Prompt: {clean_prompt}\n"
            f"Excluded IDs: {sorted(excluded_set)}\n"
            f"{project_context}\n"
            f"Kandidat Lomba:\n{comp_context}"
        )

        parsed = {}
        if comp_context:
            try:
                raw_ai = call_openrouter(user_payload, system_prompt)
                parsed = _extract_json_payload(raw_ai)
            except Exception as llm_err:
                print(f"[LLM FALLBACK] {llm_err}")
                parsed = {"summary": "", "recommendations": []}
        else:
            parsed = {"summary": "", "recommendations": []}

        recs = (
            parsed.get("recommendations")
            if isinstance(parsed.get("recommendations"), list)
            else []
        )

        normalized_recs = []
        seen_ids: set[str] = set()
        for r in recs:
            rid = str(r.get("id") or r.get("nama_lomba") or "").strip()
            if not rid or rid in excluded_set or rid in seen_ids:
                continue
            seen_ids.add(rid)

            db_comp = comp_lookup.get(rid)
            try:
                score = int(float(r.get("kecocokan_persen") or 0))
            except Exception:
                score = 0
            score = max(0, min(100, score))

            note = _sanitize_text(r.get("catatan_kurang_cocok"))
            if score <= 50 and not note:
                note = f"Kecocokan {score}% (<= 50%) kurang relevan dengan proyek Anda."

            normalized_recs.append(
                {
                    "id": rid,
                    "nama_lomba": _sanitize_text(r.get("nama_lomba"))
                    or (db_comp.title if db_comp else "Lomba IT"),
                    "kategori": _sanitize_text(r.get("kategori"))
                    or (getattr(db_comp, "category", None) if db_comp else None)
                    or "kompetisi",
                    "persyaratan": _sanitize_text(r.get("persyaratan"))
                    or (db_comp.requirements if db_comp else None)
                    or "Sesuai ketentuan",
                    "tingkatan": _sanitize_text(r.get("tingkatan"))
                    or (getattr(db_comp, "level", None) if db_comp else None)
                    or "nasional",
                    "instagram_url": _sanitize_text(r.get("instagram_url"))
                    or (db_comp.social_media_link if db_comp else ""),
                    "deadline": (
                        _format_deadline(getattr(db_comp, "deadline", None))
                        if db_comp
                        else _format_deadline(r.get("deadline"))
                    ),
                    "kecocokan_persen": score,
                    "catatan_kurang_cocok": note,
                    "kekurangan_proyek": [
                        _sanitize_text(x)
                        for x in (r.get("kekurangan_proyek") or [])
                        if _sanitize_text(x)
                    ],
                    "saran_perbaikan": [
                        _sanitize_text(x)
                        for x in (r.get("saran_perbaikan") or [])
                        if _sanitize_text(x)
                    ],
                }
            )

        strong_recs = [x for x in normalized_recs if x["kecocokan_persen"] > 50][:3]
        weak_recs = [x for x in normalized_recs if x["kecocokan_persen"] <= 50][:3]

        # Fallback: jika di database tidak ada yang cocok (> 50%), cari langsung di Instagram
        if not strong_recs:
            live_candidates = _live_search_instagram_competitions(
                prompt_text=f"{clean_prompt} {project_context[:300]}",
                audience=user_audience,
                max_days=MAX_DEADLINE_DAYS,
                results_limit=25,
            )
            if live_candidates:
                _upsert_live_competitions(db, live_candidates)

                live_lookup: dict[str, dict] = {}
                live_context = ""
                for item in live_candidates:
                    if item["id"] in excluded_set:
                        continue
                    live_lookup[item["id"]] = item
                    live_context += (
                        f"- id: {item['id']} | nama: {item['title']} "
                        f"| kategori: {item['category']} | tingkatan: {item['level']} "
                        f"| deadline: {_format_deadline(item['deadline'])} "
                        f"| syarat: {item['requirements']} "
                        f"| deskripsi: {item['description'][:200]} "
                        f"| ig: {item['social_media_link']}\n"
                    )

                if live_context:
                    try:
                        live_raw = call_openrouter(
                            f"Kategori Pengguna: {user_audience}\n"
                            f"Prompt: {clean_prompt}\n"
                            f"Excluded IDs: {sorted(excluded_set)}\n"
                            f"{project_context}\n"
                            f"Kandidat Live Instagram:\n{live_context}",
                            system_prompt,
                        )
                        live_parsed = _extract_json_payload(live_raw)
                        for r in live_parsed.get("recommendations") or []:
                            rid = str(r.get("id") or "").strip()
                            src = live_lookup.get(rid)
                            if not src or rid in seen_ids:
                                continue
                            seen_ids.add(rid)
                            try:
                                score = int(float(r.get("kecocokan_persen") or 65))
                            except Exception:
                                score = 65
                            score = max(0, min(100, score))
                            note = _sanitize_text(r.get("catatan_kurang_cocok"))
                            if score <= 50 and not note:
                                note = (
                                    f"Kecocokan {score}% (<= 50%) kurang relevan "
                                    "dengan proyek Anda."
                                )
                            normalized_recs.append(
                                {
                                    "id": rid,
                                    "nama_lomba": _sanitize_text(r.get("nama_lomba"))
                                    or src["title"],
                                    "kategori": _sanitize_text(r.get("kategori"))
                                    or src["category"],
                                    "persyaratan": _sanitize_text(r.get("persyaratan"))
                                    or src["requirements"],
                                    "tingkatan": _sanitize_text(r.get("tingkatan"))
                                    or src["level"],
                                    "instagram_url": src["social_media_link"],
                                    "deadline": _format_deadline(src["deadline"]),
                                    "kecocokan_persen": score,
                                    "catatan_kurang_cocok": note,
                                    "kekurangan_proyek": [
                                        _sanitize_text(x)
                                        for x in (r.get("kekurangan_proyek") or [])
                                        if _sanitize_text(x)
                                    ],
                                    "saran_perbaikan": [
                                        _sanitize_text(x)
                                        for x in (r.get("saran_perbaikan") or [])
                                        if _sanitize_text(x)
                                    ],
                                }
                            )
                        strong_recs = [
                            x for x in normalized_recs if x["kecocokan_persen"] > 50
                        ][:3]
                        weak_recs = [
                            x for x in normalized_recs if x["kecocokan_persen"] <= 50
                        ][:3]
                        if live_parsed.get("summary"):
                            parsed["summary"] = live_parsed["summary"]
                    except Exception as live_err:
                        print(f"[LIVE IG LLM WARNING] {live_err}")

        if strong_recs:
            selected_recs = strong_recs
            summary_text = (
                _sanitize_text(parsed.get("summary"))
                or f"Berikut rekomendasi lomba khusus {user_audience} dengan kecocokan di atas 50%."
            )
            stored_response = json.dumps(
                {"summary": summary_text, "recommendations": selected_recs},
                ensure_ascii=False,
            )
            awaiting_confirm = False
        else:
            if not weak_recs and competitions:
                weak_recs = _build_fallback_recommendations(
                    competitions, excluded_set, limit=3, default_score=42
                )
            selected_recs = []
            summary_text = (
                "Mohon maaf, baik di database EduMate AI maupun hasil pencarian langsung "
                "Instagram belum ada lomba aktif (deadline <= 30 hari) dengan kecocokan "
                "di atas 50% yang cukup relevan untuk proyek Anda. "
                'Jika tetap ingin melihat opsi <= 50% beserta catatannya, ketik "rekomendasikan".'
            )
            stored_response = PENDING_LOW_PREFIX + json.dumps(
                {"summary": summary_text, "recommendations": weak_recs},
                ensure_ascii=False,
            )
            awaiting_confirm = True

        new_chat = ChatSession(
            session_id=active_session_id,
            user_id=current_user.id,
            prompt=clean_prompt or clean_github or "Analisis berkas",
            response=stored_response,
            uploaded_file_path=saved_file_path,
        )

        db.add(new_chat)
        db.add(
            UserActivity(
                user_id=current_user.id,
                activity_type=f"Tanya AI Lomba ({user_audience})",
                description=f"[{active_session_id}] {(clean_prompt or 'Analisis projek')[:40]}",
            )
        )
        db.commit()
        db.refresh(new_chat)

        return {
            "id": new_chat.id,
            "session_id": active_session_id,
            "audience": user_audience,
            "awaiting_low_match_confirmation": awaiting_confirm,
            "prompt": new_chat.prompt,
            "response": summary_text,
            "recommendations": selected_recs,
            "file_path": new_chat.uploaded_file_path,
            "created_at": new_chat.created_at,
        }

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Terjadi kesalahan saat memproses pertanyaan: {str(e)}",
        )
    finally:
        if saved_file_path and os.path.exists(saved_file_path):
            try:
                os.remove(saved_file_path)
            except Exception as cleanup_err:
                print(f"[TMP CLEANUP WARNING] {cleanup_err}")


@router.get("/history")
async def get_student_chat_history(
    session_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    user_audience = _get_user_audience(current_user)
    _prune_and_refresh_competitions(
        db, audience=user_audience, min_needed=3, allow_apify_sync=False
    )

    query = db.query(ChatSession).filter(ChatSession.user_id == current_user.id)
    if session_id:
        query = query.filter(ChatSession.session_id == session_id)

    chats = query.order_by(ChatSession.created_at.desc()).all()

    history_data = []
    for chat in chats:
        recs = []
        raw_resp = chat.response or ""
        awaiting_confirm = False

        if raw_resp.startswith(PENDING_LOW_PREFIX):
            awaiting_confirm = True
            try:
                parsed = json.loads(raw_resp[len(PENDING_LOW_PREFIX) :])
                summary = parsed.get("summary") or raw_resp
            except Exception:
                summary = raw_resp
        else:
            summary = raw_resp
            try:
                parsed = json.loads(raw_resp or "{}")
                if isinstance(parsed, dict):
                    summary = parsed.get("summary") or summary
                    if isinstance(parsed.get("recommendations"), list):
                        recs = parsed["recommendations"]
            except Exception:
                pass

        history_data.append(
            {
                "id": chat.id,
                "session_id": chat.session_id or f"legacy-{chat.id}",
                "prompt": chat.prompt,
                "response": summary,
                "recommendations": recs,
                "awaiting_low_match_confirmation": awaiting_confirm,
                "file_path": chat.uploaded_file_path,
                "created_at": chat.created_at.isoformat() if chat.created_at else None,
            }
        )

    return {"status": "success", "total": len(history_data), "data": history_data}


@router.delete("/history/{chat_id}")
async def delete_student_chat_history(
    chat_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    chat = (
        db.query(ChatSession)
        .filter(ChatSession.id == chat_id, ChatSession.user_id == current_user.id)
        .first()
    )
    if not chat:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Riwayat tidak ditemukan."
        )

    if chat.uploaded_file_path and os.path.exists(chat.uploaded_file_path):
        try:
            os.remove(chat.uploaded_file_path)
        except Exception as e:
            print(f"[FILE DELETE WARNING] {e}")

    db.delete(chat)
    db.commit()
    return {"status": "success", "message": f"Riwayat {chat_id} dihapus."}
