import tempfile
from pathlib import Path
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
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
                import io

                reader = PdfReader(io.BytesIO(raw))
                pdf_txt = "\n".join(page.extract_text() or "" for page in reader.pages)
                parts.append(pdf_txt[:6000])
            except Exception:
                parts.append(
                    f"(File rubrik PDF {rubric_file.filename} terunggah; baca manual bila perlu.)"
                )
    return "\n\n".join(parts)


@router.post("/video-review")
async def video_review(
    video: UploadFile = File(...),
    rubric_file: UploadFile | None = File(default=None),
    rubric_text: str = Form(default=""),
    run_transcribe: bool = Form(default=True),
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

    return {"filename": video.filename, **result}
