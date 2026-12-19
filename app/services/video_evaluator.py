import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv

    load_dotenv(override=True)
except Exception:
    pass

APP_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = APP_DIR / "services" / "scripts"
SKILL_PATH = APP_DIR / "services" / "rubric_skill.md"


def _read_text(path: Path, limit: int = 12000) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")[:limit]


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return default


def _basic_metadata(video_path: Path) -> dict[str, Any]:
    size_bytes = video_path.stat().st_size if video_path.exists() else 0
    return {
        "file": video_path.name,
        "ext": video_path.suffix.lower().lstrip("."),
        "size_mb": round(size_bytes / 1e6, 2),
        "ffmpeg_extracted": False,
    }


def _build_env_with_ffmpeg() -> dict[str, str]:
    env = os.environ.copy()
    try:
        import imageio_ffmpeg

        exe = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if exe.exists():
            shim_dir = Path(tempfile.gettempdir()) / "edumate_ffmpeg_shim"
            shim_dir.mkdir(parents=True, exist_ok=True)
            ffmpeg_shim = shim_dir / "ffmpeg.exe"
            if not ffmpeg_shim.exists():
                ffmpeg_shim.write_bytes(exe.read_bytes())
            env["PATH"] = f"{shim_dir};{env.get('PATH', '')}"
    except Exception:
        pass
    return env


def run_dosen_prepare(
    video_path: Path,
    out_dir: Path,
    rubric_text: str = "",
    run_transcribe: bool = True,
    budget_s: float = 120.0,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    prep_script = SCRIPTS_DIR / "prepare_video.py"
    if not prep_script.exists():
        raise FileNotFoundError(f"prepare_video.py tidak ditemukan di {prep_script}")

    cmd = [
        sys.executable,
        str(prep_script),
        str(video_path),
        "--out",
        str(out_dir),
        "--budget",
        str(budget_s),
        "--name-pattern",
        "",
    ]

    env = _build_env_with_ffmpeg()
    prep_error: str | None = None
    ffmpeg_missing = False
    returncode = -1

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=int(budget_s) + 30,
            env=env,
        )
        returncode = proc.returncode
        if proc.returncode not in (0, 3):
            err_text = (proc.stderr or proc.stdout or "prepare_video.py gagal").strip()
            if (
                "WinError 2" in err_text
                or "ffprobe" in err_text.lower()
                or "ffmpeg" in err_text.lower()
            ):
                ffmpeg_missing = True
                prep_error = (
                    "ffprobe/ffmpeg belum lengkap di PATH Windows; "
                    "evaluasi memakai metadata dasar."
                )
            else:
                prep_error = err_text[-500:]
    except FileNotFoundError:
        ffmpeg_missing = True
        prep_error = (
            "ffprobe/ffmpeg belum lengkap di PATH Windows; "
            "evaluasi memakai metadata dasar."
        )
    except subprocess.TimeoutExpired:
        prep_error = (
            "Ekstraksi video melewati batas waktu; "
            "evaluasi memakai data yang sempat tersedia."
        )

    transcript_text = ""
    wav_path = out_dir / "audio_16k.wav"
    transcribe_script = SCRIPTS_DIR / "transcribe.py"
    if (
        not ffmpeg_missing
        and run_transcribe
        and wav_path.exists()
        and transcribe_script.exists()
    ):
        try:
            t_proc = subprocess.run(
                [
                    sys.executable,
                    str(transcribe_script),
                    "--audio",
                    str(wav_path),
                    "--out",
                    str(out_dir),
                    "--budget",
                    "60",
                ],
                capture_output=True,
                text=True,
                timeout=95,
                env=env,
            )
            if t_proc.returncode == 0:
                for cand in ("transcript.txt", "transcript_subtitle.txt"):
                    p = out_dir / cand
                    if p.exists():
                        transcript_text = _read_text(p, limit=8000)
                        break
        except Exception:
            pass

    metadata = _read_json(out_dir / "metadata.json", {})
    if not metadata:
        metadata = _basic_metadata(video_path)

    return {
        "prep_returncode": returncode,
        "prep_error": prep_error,
        "ffmpeg_available": not ffmpeg_missing,
        "summary": _read_text(out_dir / "summary.md", limit=6000),
        "metadata": metadata,
        "compliance": _read_json(out_dir / "compliance.json", []),
        "visual_change": _read_json(out_dir / "visual_change.json", {}),
        "audio_stats": _read_json(out_dir / "audio_stats.json", {}),
        "transcript": transcript_text,
        "rubric_text": rubric_text[:6000],
    }


def _extract_json_block(raw: str) -> dict[str, Any] | None:
    raw = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    candidate = fence.group(1) if fence else raw
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end == -1:
        return None
    try:
        return json.loads(candidate[start : end + 1])
    except Exception:
        return None


def _call_groq_for_table(prompt: str) -> dict[str, Any] | None:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        print("[video_evaluator] GROQ_API_KEY kosong.")
        return None
    try:
        import httpx
    except ImportError:
        print("[video_evaluator] httpx belum terpasang.")
        return None

    primary_model = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b").strip()
    if not primary_model:
        primary_model = "qwen/qwen3.8-27b"
    models = [primary_model]
    if "openai/gpt-oss-20b" not in models:
        models.append("openai/gpt-oss-20b")

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    for model in models:
        payload = {
            "model": model,
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
            "max_tokens": 2048,
            "messages": [
                {
                    "role": "system",
                    "content": "Kembalikan hanya JSON valid sesuai skema yang diminta.",
                },
                {"role": "user", "content": prompt},
            ],
        }
        try:
            with httpx.Client(timeout=45.0) as client:
                resp = client.post(url, headers=headers, json=payload)
                if resp.status_code != 200:
                    print(
                        f"[video_evaluator] Groq {model} status {resp.status_code}: "
                        f"{resp.text[:200]}"
                    )
                    continue
                content = resp.json()["choices"][0]["message"]["content"]
                parsed = _extract_json_block(content)
                if parsed and isinstance(parsed.get("tabel_penilaian"), list):
                    return parsed
                print(f"[video_evaluator] Groq {model} gagal parse JSON tabel.")
        except Exception as exc:
            print(f"[video_evaluator] Groq {model} error: {exc}")

    return None


def _fallback_table(artifacts: dict[str, Any]) -> dict[str, Any]:
    note = (
        artifacts.get("prep_error")
        or "Kunci GROQ_API_KEY belum terbaca atau sedang limit."
    )
    rows = [
        {
            "aspek": "Konten & Demo",
            "kelebihan": "File video berhasil diterima oleh endpoint review EduMate AI.",
            "kekurangan": note,
            "catatan_peluang_menang": (
                "Pastikan demo purwarupa berjalan nyata dan sesuai rubrik lomba."
            ),
        },
        {
            "aspek": "Visual & Kepatuhan",
            "kelebihan": (
                f"Metadata dasar terbaca ({artifacts['metadata'].get('file', '-')}, "
                f"{artifacts['metadata'].get('size_mb', 0)} MB)."
            ),
            "kekurangan": (
                "Frame contact sheet belum terekstrak otomatis di environment ini."
            ),
            "catatan_peluang_menang": (
                "Pastikan resolusi >= 720p, orientasi sesuai, dan teks layar terbaca."
            ),
        },
        {
            "aspek": "Audio & Penyampaian",
            "kelebihan": "Alur evaluasi siap menerima transkrip atau ringkasan presentasi.",
            "kekurangan": "Statistik audio LUFS/transkrip otomatis belum tersedia.",
            "catatan_peluang_menang": (
                "Jaga volume stabil, hindari clipping, dan jelaskan struktur "
                "masalah-solusi-demo."
            ),
        },
    ]
    return {
        "ringkasan": (
            "Evaluasi cadangan aktif karena ekstraksi penuh/LLM belum merespons."
        ),
        "tabel_penilaian": rows,
        "catatan_tambahan_menang": [
            "Tampilkan demo aplikasi/alat yang benar-benar berjalan, bukan sekadar slide.",
            "Sebutkan data/metrik pembanding yang jelas di awal presentasi.",
            "Pastikan durasi, resolusi, dan audio terdengar jelas tanpa clipping.",
        ],
    }


def evaluate_video_presentation(
    video_path: Path,
    rubric_text: str = "",
    run_transcribe: bool = True,
) -> dict[str, Any]:
    skill_text = _read_text(SKILL_PATH, limit=3000)
    with tempfile.TemporaryDirectory(prefix="edumate_vid_") as tmp:
        artifacts = run_dosen_prepare(
            video_path=video_path,
            out_dir=Path(tmp),
            rubric_text=rubric_text,
            run_transcribe=run_transcribe,
        )

    prompt = f"""
Nilai video presentasi lomba inovasi berdasarkan aturan dan rubrik berikut.
Jika ffmpeg_available bernilai false, JANGAN mengisi tabel dengan "Tidak dapat dinilai (N/A)".
Tetap isi kolom kelebihan, kekurangan, dan catatan_peluang_menang secara realistis berdasarkan metadata file, parameter rubrik lomba, dan ekspektasi juri, lalu tandai keterbatasan ekstraksi teknis (frame/audio/transkrip) sebagai catatan verifikasi juri manusia.

ATURAN SKILL DOSEN:
{skill_text}

RUBRIK / PARAMETER LOMBA TAMBAHAN DARI PENGGUNA:
{rubric_text or "(Gunakan bobot default Konten 40%, Visual 30%, Penyampaian 30%)"}

DATA EKSTRAKSI VIDEO:
- ffmpeg_available: {artifacts["ffmpeg_available"]}
- Metadata: {json.dumps(artifacts["metadata"], ensure_ascii=False)}
- Compliance: {json.dumps(artifacts["compliance"], ensure_ascii=False)}
- Visual Change: {json.dumps(artifacts["visual_change"], ensure_ascii=False)}
- Audio Stats: {json.dumps(artifacts["audio_stats"], ensure_ascii=False)}
- Summary: {artifacts["summary"] or "(Belum ada summary dari prepare_video.py)"}
- Transcript: {artifacts["transcript"] or "(Tidak ada transkrip)"}
- Prep Error: {artifacts["prep_error"] or "(Tidak ada)"}

Kembalikan JSON dengan format PERSIS:
{{
  "ringkasan": "1-2 kalimat ringkasan",
  "tabel_penilaian": [
    {{
      "aspek": "Konten / Visual / Penyampaian / Sub-indikator",
      "kelebihan": "poin kelebihan",
      "kekurangan": "poin kekurangan",
      "catatan_peluang_menang": "saran spesifik menaikkan skor juri"
    }}
  ],
  "catatan_tambahan_menang": ["poin 1", "poin 2", "poin 3"]
}}
"""
    result = _call_groq_for_table(prompt)
    if not result or not isinstance(result.get("tabel_penilaian"), list):
        result = _fallback_table(artifacts)

    result["metadata"] = artifacts["metadata"]
    result["compliance"] = artifacts["compliance"]
    result["prep_error"] = artifacts["prep_error"]
    result["ffmpeg_available"] = artifacts["ffmpeg_available"]
    return result
