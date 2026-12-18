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

# Maksimal 1 bulan (30 hari) dari saat pengguna bertanya
MAX_DEADLINE_DAYS = 30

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

# Kata kunci WAJIB (minimal satu harus ada)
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

# Kata kunci yang WAJIB DITOLAK jika dominan (non-lomba)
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

# Kata kunci audiens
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


def _get_user_audience(user: User) -> str:
    """
    Tentukan audiens dari email register:
    - Email kampus (.ac.id, .edu, student., dll.) -> 'mahasiswa'
    - Selain email kampus (@gmail.com, dll.) -> 'siswa'
    """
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
    """
    Deteksi apakah lomba ditujukan untuk 'mahasiswa', 'siswa', atau 'umum'.
    """
    combined = f"{text} {explicit_level}".lower()
    is_mhs = any(k in combined for k in MAHASISWA_KEYWORDS)
    is_siswa = any(k in combined for k in SISWA_KEYWORDS)

    if is_mhs and not is_siswa:
        return "mahasiswa"
    if is_siswa and not is_mhs:
        return "siswa"
    if is_mhs and is_siswa:
        return "umum"
    return "umum"


def _is_valid_competition(caption: str) -> bool:
    """Filter ketat: hanya kompetisi/lomba/pendanaan, tolak webinar/seminar/dll."""
    lower = caption.lower()
    has_comp = any(k in lower for k in COMPETITION_KEYWORDS)
    has_reject = any(k in lower for k in REJECT_KEYWORDS)

    if not has_comp:
        return False
    # Tolak jika mengandung kata webinar/seminar kecuali memang lomba/pendanaan resmi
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
    Ekstrak tanggal deadline asli dari caption postingan Instagram.
    Contoh yang didukung:
    - "15 Januari 2027", "20 Des 2026"
    - "2027-01-15", "15/01/2027", "15-01-2027"
    """
    text = _sanitize_text(caption)
    if not text:
        return None

    # 1. Prioritaskan baris yang menyebut deadline / pendaftaran / close / tutup
    lines = text.splitlines()
    priority_lines = [
        ln
        for ln in lines
        if any(
            k in ln.lower()
            for k in (
                "deadline",
                "dl",
                "tutup",
                "close",
                "batas",
                "pendaftaran",
                "registrasi",
                "s.d",
                "sd",
            )
        )
    ]
    search_pool = priority_lines + lines

    month_pattern = "|".join(MONTH_MAP.keys())
    regex_text_date = re.compile(
        rf"\b(\d{{1,2}})\s+({month_pattern})\.?\s+(\d{{4}})\b",
        re.IGNORECASE,
    )
    regex_iso = re.compile(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b")
    regex_dmy = re.compile(r"\b(\d{1,2})[-/](\d{1,2})[-/](\d{4})\b")

    for line in search_pool:
        m = regex_text_date.search(line)
        if m:
            day, mon_str, year = int(m.group(1)), m.group(2).lower(), int(m.group(3))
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
        dt = datetime(raw_deadline.year, raw_deadline.month, raw_deadline.day)
    else:
        text = _sanitize_text(str(raw_deadline))
        if not text:
            return None
        extracted = _extract_deadline_from_caption(text)
        if extracted:
            return extracted
        normalized = text.replace("Z", "+00:00")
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


def _fetch_apify_competitions() -> list[dict]:
    token = (
        os.getenv("APIFY_TOKEN", "").strip() or os.getenv("APIFY_API_TOKEN", "").strip()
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

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        upper_bound = now + timedelta(days=MAX_DEADLINE_DAYS)
        parsed_items: list[dict] = []

        for row in rows:
            if not isinstance(row, dict):
                continue
            caption = _sanitize_text(
                row.get("caption") or row.get("text") or row.get("title")
            )
            if not caption or not _is_valid_competition(caption):
                continue

            # Ambil deadline asli dari field Apify atau ekstrak dari caption (TANPA tanggal default palsu)
            dl_dt = _parse_deadline_dt(
                row.get("deadline") or row.get("tanggal_deadline")
            )
            if dl_dt is None:
                dl_dt = _extract_deadline_from_caption(caption)
            if dl_dt is None or dl_dt < now or dl_dt > upper_bound:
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
                    "deadline": dl_dt,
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


def _prune_and_refresh_competitions(
    db: Session,
    audience: str,
    min_needed: int = 3,
    allow_apify_sync: bool = False,
) -> list[Competition]:
    """
    1. Hapus lomba dari DB yang deadlinenya sudah lewat (< now),
       lebih dari 30 hari (> now + 30 hari), atau bukan lomba (webinar).
    2. Jika kurang, sinkronkan dari dataset Apify (hanya jika allow_apify_sync=True).
    3. Kembalikan kandidat yang cocok dengan audiens user ('mahasiswa' atau 'siswa').
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    upper_bound = now + timedelta(days=MAX_DEADLINE_DAYS)

    all_comps = db.query(Competition).order_by(Competition.created_at.desc()).all()
    deleted_any = False

    for comp in all_comps:
        full_text = f"{comp.title or ''} {comp.description or ''}"
        parsed_dl = _parse_deadline_dt(getattr(comp, "deadline", None))

        if not _is_valid_competition(full_text):
            db.delete(comp)
            deleted_any = True
            continue

        if parsed_dl is not None and (parsed_dl < now or parsed_dl > upper_bound):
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

    # Filter ketat berdasarkan audiens user ('mahasiswa' hanya lihat mahasiswa/umum; 'siswa' hanya lihat siswa/umum)
    matched: list[Competition] = []
    for c in remaining:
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
) -> list[dict]:
    items = []
    for c in competitions:
        cid = str(c.id)
        if cid in excluded_ids:
            continue
        score = 65 if len(items) == 0 else 58 if len(items) == 1 else 52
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
                "catatan_kurang_cocok": "",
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

        if file and file.filename:
            file_ext = os.path.splitext(file.filename)[1].lower()
            filename = f"{current_user.id}_{int(datetime.now().timestamp())}{file_ext}"
            saved_file_path = os.path.join(UPLOAD_DIR, filename)

            with open(saved_file_path, "wb") as buffer:
                shutil.copyfileobj(file.file, buffer)

            try:
                extracted_text = extract_text_from_file(saved_file_path, file_ext)
            except Exception as doc_err:
                print(f"[DOC EXTRACT WARNING] {doc_err}")
                extracted_text = ""

            clean_doc = _sanitize_text(extracted_text)
            if clean_doc:
                project_context += f"\nDOKUMEN PROJEK:\n{clean_doc[:1500]}\n"

        if clean_github:
            project_context += _fetch_github_summary(clean_github)

        competitions = _prune_and_refresh_competitions(
            db, audience=user_audience, min_needed=3, allow_apify_sync=True
        )

        if not competitions:
            warning_msg = (
                f"Belum ada lomba aktif khusus {user_audience} dengan deadline maksimal 1 bulan ke depan "
                "di database saat ini."
            )
            new_chat = ChatSession(
                session_id=active_session_id,
                user_id=current_user.id,
                prompt=clean_prompt or clean_github or "Analisis berkas",
                response=warning_msg,
                uploaded_file_path=saved_file_path,
            )
            db.add(new_chat)
            db.commit()
            db.refresh(new_chat)
            return {
                "id": new_chat.id,
                "session_id": active_session_id,
                "prompt": new_chat.prompt,
                "response": new_chat.response,
                "recommendations": [],
                "file_path": new_chat.uploaded_file_path,
                "created_at": new_chat.created_at,
            }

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
            f"(terdeteksi dari email: {current_user.email}). "
            f"Pilih MAKSIMAL 3 lomba paling cocok khusus untuk **{user_audience}** dari daftar kandidat "
            "(seperti OLIVIA, GEMASTIK, PKM, WIBAWA, PIMNAS, atau lomba IT/pendanaan lainnya yang aktif maksimal 1 bulan ke depan).\n"
            "DILARANG merekomendasikan webinar/seminar atau lomba yang bukan untuk kategori pengguna.\n"
            "ATURAN:\n"
            "1. Prioritaskan kecocokan > 50%. Jika terpaksa memberi < 50%, isi catatan_kurang_cocok.\n"
            "2. Kembalikan HANYA JSON valid dengan format:\n"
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
        try:
            raw_ai = call_openrouter(user_payload, system_prompt)
            parsed = _extract_json_payload(raw_ai)
        except Exception as llm_err:
            print(f"[LLM FALLBACK] {llm_err}")
            parsed = {
                "summary": f"Layanan LLM sedang gangguan; menampilkan kandidat aktif khusus {user_audience}.",
                "recommendations": [],
            }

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
                    "catatan_kurang_cocok": _sanitize_text(
                        r.get("catatan_kurang_cocok")
                    )
                    or (
                        "Kecocokan di bawah 50%, tidak disarankan."
                        if score < 50
                        else ""
                    ),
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

        above_50 = [x for x in normalized_recs if x["kecocokan_persen"] > 50]
        below_50 = [x for x in normalized_recs if x["kecocokan_persen"] <= 50]
        clean_recs = (above_50 + below_50)[:3]

        if len(clean_recs) < 3:
            existing_ids = {str(x["id"]) for x in clean_recs}
            extra = _build_fallback_recommendations(
                competitions,
                excluded_set | existing_ids,
                limit=3 - len(clean_recs),
            )
            clean_recs = (clean_recs + extra)[:3]

        summary_text = (
            _sanitize_text(parsed.get("summary"))
            or f"Berikut 3 rekomendasi lomba khusus {user_audience} yang paling sesuai dengan projek Anda."
        )

        new_chat = ChatSession(
            session_id=active_session_id,
            user_id=current_user.id,
            prompt=clean_prompt or clean_github or "Analisis berkas",
            response=json.dumps(
                {"summary": summary_text, "recommendations": clean_recs},
                ensure_ascii=False,
            ),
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
            "prompt": new_chat.prompt,
            "response": summary_text,
            "recommendations": clean_recs,
            "file_path": new_chat.uploaded_file_path,
            "created_at": new_chat.created_at,
        }

    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Terjadi kesalahan saat memproses pertanyaan: {str(e)}",
        )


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
        summary = chat.response
        try:
            parsed = json.loads(chat.response or "{}")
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
