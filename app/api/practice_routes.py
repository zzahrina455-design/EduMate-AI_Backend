import io
import json
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models import PitchingSession, User, UserActivity
from app.services.video_evaluator import evaluate_video_presentation

router = APIRouter(prefix="/practice", tags=["Practice"])

ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


def _extract_rubric_text(rubric_file: UploadFile | None, rubric_text: str) -> str:
    parts = []
    if rubric_text and rubric_text.strip():
        parts.append(rubric_text.strip())
    if rubric_file and rubric_file.filename:
        raw = rubric_file.file.read()
        ext = Path(rubric_file.filename).suffix.lower()
        if ext in {".txt", ".md", ".csv", ".json"}:
            parts.append(raw.decode("utf-8", errors="replace")[:6000])
        elif ext == ".pdf":
            try:
                from pypdf import PdfReader

                reader = PdfReader(io.BytesIO(raw))
                pdf_txt = "\n".join(page.extract_text() or "" for page in reader.pages)
                parts.append(pdf_txt[:6000])
            except Exception:
                parts.append(
                    f"(File rubrik PDF {rubric_file.filename} terunggah; baca manual bila perlu.)"
                )
    return "\n\n".join(parts)


def _parse_feedback(raw: str | None, fallback_filename: str | None) -> dict:
    if not raw:
        return {"filename": fallback_filename, "ringkasan": "", "tabel_penilaian": []}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            parsed.setdefault("filename", fallback_filename)
            return parsed
    except Exception:
        pass
    return {
        "filename": fallback_filename,
        "ringkasan": raw,
        "tabel_penilaian": [],
    }


@router.post("/video-review")
async def video_review(
    video: UploadFile = File(...),
    rubric_file: UploadFile | None = File(default=None),
    rubric_text: str = Form(default=""),
    run_transcribe: bool = Form(default=True),
    user_id: Optional[int] = Form(default=None),
    db: Session = Depends(get_db),
):
    ext = Path(video.filename or "").suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTS:
        raise HTTPException(status_code=400, detail="Format video tidak didukung.")

    combined_rubric = _extract_rubric_text(rubric_file, rubric_text)

    with tempfile.TemporaryDirectory(prefix="practice_upload_") as tmp:
        saved_video = Path(tmp) / f"input{ext}"
        content = await video.read()
        if not content:
            raise HTTPException(status_code=400, detail="File video kosong.")
        saved_video.write_bytes(content)

        try:
            result = evaluate_video_presentation(
                video_path=saved_video,
                rubric_text=combined_rubric,
                run_transcribe=run_transcribe,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        except Exception as exc:
            raise HTTPException(
                status_code=500, detail=f"Gagal mengevaluasi video: {exc}"
            )

    payload = {"filename": video.filename, **result}
    history_id: Optional[int] = None

    if user_id is not None:
        user_exists = db.query(User.id).filter(User.id == user_id).first()
        if user_exists:
            pitching = PitchingSession(
                user_id=user_id,
                proposal_path=video.filename,
                mode="video_review",
                transcript=result.get("transcript"),
                ai_feedback=json.dumps(payload, ensure_ascii=False),
            )
            db.add(pitching)
            db.add(
                UserActivity(
                    user_id=user_id,
                    activity_type="practice_video_review",
                    description=f"Review video: {video.filename or 'video'}",
                )
            )
            db.commit()
            db.refresh(pitching)
            history_id = pitching.id

    return {**payload, "history_id": history_id, "type": "practice"}


@router.get("/history")
def list_practice_history(
    user_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(PitchingSession)
    if user_id is not None:
        query = query.filter(PitchingSession.user_id == user_id)

    rows = query.order_by(PitchingSession.created_at.desc()).limit(50).all()
    items = [
        {
            "id": row.id,
            "type": "practice",
            "filename": row.proposal_path,
            "mode": row.mode,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "feedback": _parse_feedback(row.ai_feedback, row.proposal_path),
        }
        for row in rows
    ]
    return {"data": items}


@router.delete("/history/{history_id}")
def delete_practice_history(
    history_id: int,
    user_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(PitchingSession).filter(PitchingSession.id == history_id)
    if user_id is not None:
        query = query.filter(PitchingSession.user_id == user_id)

    row = query.first()
    if not row:
        raise HTTPException(status_code=404, detail="Riwayat latihan tidak ditemukan.")

    db.delete(row)
    db.commit()
    return {"deleted": True, "id": history_id}
