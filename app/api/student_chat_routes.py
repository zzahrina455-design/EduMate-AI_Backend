import json
import os
import re
import shutil
from datetime import datetime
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

UPLOAD_DIR = "uploads/chat_files"
os.makedirs(UPLOAD_DIR, exist_ok=True)


def _sanitize_text(value: Optional[str]) -> str:
    """Bersihkan surrogate / karakter UTF-8 bermasalah agar aman di DB & JSON."""
    if not value:
        return ""
    return (
        value.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore").strip()
    )


def _format_deadline(raw_deadline) -> str:
    if not raw_deadline:
        return "Cek postingan IG"
    if hasattr(raw_deadline, "strftime"):
        return raw_deadline.strftime("%d %b %Y")
    return _sanitize_text(str(raw_deadline)) or "Cek postingan IG"


def _fetch_github_summary(github_url: str) -> str:
    """Ambil ringkasan repo publik GitHub (opsional, aman jika gagal)."""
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

        # 1. Ekstrak teks dari berkas (PDF, Word, JPG/PNG)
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

        # 2. Konteks GitHub jika ada
        if clean_github:
            project_context += _fetch_github_summary(clean_github)

        # 3. Ambil kandidat lomba dari database
        competitions = (
            db.query(Competition)
            .order_by(Competition.created_at.desc())
            .limit(25)
            .all()
        )

        if not competitions:
            warning_msg = (
                "Database lomba Instagram belum tersedia. "
                "Silakan sinkronkan data lomba terlebih dahulu."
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
            "Kamu adalah EduMate AI. Analisis projek mahasiswa dan pilih MAKSIMAL 3 lomba paling cocok "
            "dari daftar kandidat yang belum pernah direkomendasikan.\n"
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
            f"Prompt: {clean_prompt}\n"
            f"Excluded IDs: {sorted(excluded_set)}\n"
            f"{project_context}\n"
            f"Kandidat Lomba:\n{comp_context}"
        )

        raw_ai = call_openrouter(user_payload, system_prompt)
        parsed = _extract_json_payload(raw_ai)
        recs = (
            parsed.get("recommendations")
            if isinstance(parsed.get("recommendations"), list)
            else []
        )

        # Normalisasi & filter excluded_ids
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
                    "deadline": _sanitize_text(r.get("deadline"))
                    or (
                        _format_deadline(getattr(db_comp, "deadline", None))
                        if db_comp
                        else "Cek IG"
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

        # Prioritaskan > 50% dulu, lalu isi sisanya (< 50%) jika terpaksa, maksimal 3
        above_50 = [x for x in normalized_recs if x["kecocokan_persen"] > 50]
        below_50 = [x for x in normalized_recs if x["kecocokan_persen"] <= 50]
        clean_recs = (above_50 + below_50)[:3]

        if not clean_recs:
            clean_recs = _build_fallback_recommendations(
                competitions, excluded_set, limit=3
            )

        summary_text = (
            _sanitize_text(parsed.get("summary"))
            or "Berikut 3 rekomendasi lomba yang paling sesuai dengan projek Anda."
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
                activity_type="Tanya AI Lomba (Instagram RAG)",
                description=f"[{active_session_id}] {(clean_prompt or 'Analisis projek')[:40]}",
            )
        )
        db.commit()
        db.refresh(new_chat)

        return {
            "id": new_chat.id,
            "session_id": active_session_id,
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
