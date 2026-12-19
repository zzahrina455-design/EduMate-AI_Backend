#!/usr/bin/env python3
"""Transkrip bercap waktu + statistik tutur untuk menilai Penyampaian. Dua sumber: 1) Otomatis : python3 transcribe.py --audio DIR/audio_16k.wav --out DIR [--engine auto] auto = faster-whisper (model dari huggingface.co), bila gagal sherpa-onnx (model whisper-small int8 dari rilis GitHub k2-fsa; tambahkan --download-model sekali untuk mengunduh ±640 MB ke --sherpa-dir) 2) Subtitle : python3 transcribe.py --from-srt captions.srt --out DIR (.srt atau .vtt, mis. auto-caption YouTube atau transkrip manual) Keluaran di DIR: transcript.txt baris "[mm:ss] teks" speech_stats.json jumlah kata, WPM, kata pengisi, jeda, porsi segmen tak jelas Kode keluar 2 = mesin transkripsi tidak tersedia (paket belum terpasang atau model tidak bisa diunduh). Status di transcript_status.txt: DONE/FAILED/PARTIAL. Transkripsi berjalan per potongan 60 s dan bisa dilanjutkan: bila --budget habis keluar kode 3; jalankan ulang perintah yang sama sampai statusnya DONE."""

import argparse
import math
import time
import json
import os
import re
import sys

# Kata pengisi yang lazim dalam presentasi berbahasa Indonesia.
# Catatan: Whisper sering menghapus "eee/emm", jadi hitungan ini batas bawah.
FILLERS = [
    "eee",
    "ee",
    "emm",
    "em",
    "hmm",
    "eh",
    "apa namanya",
    "apa ya",
    "gitu",
    "kayak",
    "jadi jadi",
    "nah nah",
    "anu",
    "terus terus",
]


def mmss(t):
    t = max(0, int(t))
    return f"{t // 60:02d}:{t % 60:02d}"


def parse_ts(s):
    s = s.strip().replace(",", ".")
    parts = s.split(":")
    parts = [float(p) for p in parts]
    while len(parts) < 3:
        parts.insert(0, 0.0)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def from_subtitles(path):
    text = open(path, encoding="utf-8", errors="replace").read()
    segs = []
    for block in re.split(r"\n\s*\n", text):
        m = re.search(r"([0-9:.,]+)\s*-->\s*([0-9:.,]+)", block)
        if not m:
            continue
        body = block[m.end() :].strip()
        body = re.sub(r"<[^>]+>", "", body)  # tag VTT
        body = " ".join(l.strip() for l in body.splitlines() if l.strip())
        if body:
            segs.append(
                {
                    "start": parse_ts(m.group(1)),
                    "end": parse_ts(m.group(2)),
                    "text": body,
                    "avg_logprob": None,
                }
            )
    # Auto-caption YouTube sering mengulang baris; buang duplikat berurutan.
    dedup = []
    for s in segs:
        if (
            dedup
            and s["text"] == dedup[-1]["text"]
            and s["start"] - dedup[-1]["end"] <= 1.0
        ):
            dedup[-1]["end"] = s["end"]
        else:
            dedup.append(s)
    return dedup, "subtitle"


SHERPA_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-whisper-small.tar.bz2"
)
SHERPA_FILES = (
    "small-encoder.int8.onnx",
    "small-decoder.int8.onnx",
    "small-tokens.txt",
)


def load_audio(path, sr=16000):
    """Baca audio menjadi float32 mono 16 kHz tanpa PyAV (PyAV sering bentrok versi)."""
    import numpy as np
    import wave

    try:
        w = wave.open(path)
        if w.getframerate() == sr and w.getnchannels() == 1 and w.getsampwidth() == 2:
            return (
                np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)
                / 32768.0
            )
    except Exception:
        pass
    import subprocess

    raw = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            path,
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            str(sr),
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0


def cut_points(wav, sr, target):
    """Titik potong ~target detik, digeser ke 100 ms paling sunyi dalam jendela [target-6, target+2] agar kata tidak terpotong di tengah."""
    import numpy as np

    total = len(wav) / sr
    pts, t = [0.0], 0.0
    hop = int(0.1 * sr)
    while total - t > target + 2:
        lo, hi = int((t + target - 6) * sr), int((t + target + 2) * sr)
        seg = wav[lo:hi]
        n = len(seg) // hop
        if n == 0:
            break
        e = (seg[: n * hop].reshape(n, hop) ** 2).mean(axis=1)
        t = (lo + int(np.argmin(e)) * hop + hop // 2) / sr
        pts.append(round(t, 2))
    pts.append(total)
    return pts


def get_engine(engine, model_name, language, sherpa_dir, allow_download):
    """Kembalikan (nama, fungsi_transkrip(potongan)->list seg relatif) atau (None, alasan)."""
    errors = []
    if engine in ("auto", "faster-whisper"):
        try:
            from faster_whisper import WhisperModel

            model = WhisperModel(model_name, device="cpu", compute_type="int8")

            def run_fw(piece):
                segs, _ = model.transcribe(
                    piece,
                    language=language,
                    vad_filter=True,
                    beam_size=5,
                    condition_on_previous_text=False,
                )
                return [
                    {
                        "start": x.start,
                        "end": x.end,
                        "text": x.text.strip(),
                        "avg_logprob": round(x.avg_logprob, 3),
                    }
                    for x in segs
                ]

            return (f"faster-whisper/{model_name}", run_fw, 60), None
        except ImportError:
            errors.append("faster-whisper belum terpasang")
        except Exception as e:
            errors.append(
                f"faster-whisper: model tidak bisa dimuat/diunduh ({type(e).__name__}; "
                "biasanya huggingface.co belum diizinkan)"
            )
    if engine in ("auto", "sherpa"):
        try:
            import sherpa_onnx
        except ImportError:
            errors.append("sherpa-onnx belum terpasang (pip install sherpa-onnx)")
            return None, "; ".join(errors)
        d = os.path.expanduser(sherpa_dir)
        if not all(os.path.exists(os.path.join(d, f)) for f in SHERPA_FILES):
            if not allow_download:
                errors.append(
                    f"model sherpa-onnx belum ada di {d}; jalankan sekali dengan "
                    "--download-model (±640 MB dari rilis resmi GitHub k2-fsa/sherpa-onnx)"
                )
                return None, "; ".join(errors)
            import subprocess

            os.makedirs(d, exist_ok=True)
            members = " ".join(f"sherpa-onnx-whisper-small/{f}" for f in SHERPA_FILES)
            cmd = f"curl -sSL --fail '{SHERPA_URL}' | tar -xjf - -C '{d}' --strip-components=1 {members}"
            r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
            if r.returncode != 0 or not all(
                os.path.exists(os.path.join(d, f)) for f in SHERPA_FILES
            ):
                errors.append(f"unduh model sherpa gagal: {r.stderr.strip()[:200]}")
                return None, "; ".join(errors)
        rec = sherpa_onnx.OfflineRecognizer.from_whisper(
            encoder=os.path.join(d, SHERPA_FILES[0]),
            decoder=os.path.join(d, SHERPA_FILES[1]),
            tokens=os.path.join(d, SHERPA_FILES[2]),
            language=language,
            task="transcribe",
            num_threads=os.cpu_count() or 2,
        )

        def run_sherpa(piece):
            st = rec.create_stream()
            st.accept_waveform(16000, piece)
            rec.decode_stream(st)
            txt = st.result.text.strip()
            return (
                [
                    {
                        "start": 0.0,
                        "end": len(piece) / 16000,
                        "text": txt,
                        "avg_logprob": None,
                    }
                ]
                if txt
                else []
            )

        # Whisper ONNX hanya menerima <= 30 s per panggilan.
        return ("sherpa-onnx/whisper-small-int8", run_sherpa, 25), None
    return None, "; ".join(errors) or f"mesin '{engine}' tidak dikenal"


def from_audio(audio, args):
    """Transkripsi per potongan yang bisa dilanjutkan. Shell jarak jauh sering membatasi satu pemanggilan ~3 menit dan mematikan proses latar belakang, jadi hasil tiap potongan disimpan di chunks/ dan pemanggilan berikutnya melewati potongan yang sudah selesai. Mengembalikan (segs, sumber) jika selesai; (None, alasan) jika gagal; ("PARTIAL", info) jika anggaran waktu habis."""
    t0 = time.time()
    eng, err = get_engine(
        args.engine, args.model, args.language, args.sherpa_dir, args.download_model
    )
    if eng is None:
        return None, err
    name, fn, chunk_s = eng
    sr = 16000
    wav = load_audio(audio, sr)
    pts = cut_points(wav, sr, chunk_s)
    cdir = os.path.join(args.out, "chunks_" + name.split("/")[0])
    os.makedirs(cdir, exist_ok=True)
    n = len(pts) - 1
    for i in range(n):
        cp = os.path.join(cdir, f"c_{i:03d}.json")
        if os.path.exists(cp):
            continue
        if time.time() - t0 > args.budget:
            return "PARTIAL", f"{i}/{n} potongan selesai"
        off = pts[i]
        piece = wav[int(off * sr) : int(pts[i + 1] * sr)]
        segs = fn(piece)
        for x in segs:
            x["start"] += off
            x["end"] += off
        json.dump(segs, open(cp, "w"), ensure_ascii=False)
    segs = []
    for i in range(n):
        segs += json.load(open(os.path.join(cdir, f"c_{i:03d}.json")))
    return segs, name


def stats(segs, source):
    words_all = []
    speech = 0.0
    for s in segs:
        words_all += re.findall(r"[\w'-]+", s["text"].lower())
        speech += max(0.0, s["end"] - s["start"])
    joined = " " + " ".join(words_all) + " "
    fillers = {f: joined.count(f" {f} ") for f in FILLERS}
    fillers = {k: v for k, v in fillers.items() if v}
    gaps = [
        (segs[i + 1]["start"] - segs[i]["end"], segs[i]["end"])
        for i in range(len(segs) - 1)
    ]
    long_gaps = [{"at": mmss(at), "s": round(g, 1)} for g, at in gaps if g >= 3]
    span = (segs[-1]["end"] - segs[0]["start"]) if segs else 0
    lp = [s["avg_logprob"] for s in segs if s["avg_logprob"] is not None]
    unclear = [
        s for s in segs if s["avg_logprob"] is not None and s["avg_logprob"] < -1.0
    ]
    n = len(words_all)
    return {
        "source": source,
        "segments": len(segs),
        "words": n,
        "first_speech_at": mmss(segs[0]["start"]) if segs else None,
        "last_speech_at": mmss(segs[-1]["end"]) if segs else None,
        "speaking_time_s": round(speech, 1),
        "wpm_while_speaking": round(n / (speech / 60), 0) if speech else None,
        "wpm_overall": round(n / (span / 60), 0) if span else None,
        "fillers": fillers,
        "filler_per_100_words": (
            round(100 * sum(fillers.values()) / n, 1) if n else None
        ),
        "gaps_over_3s": long_gaps,
        "unclear_segments": len(unclear),
        "unclear_ratio": round(len(unclear) / len(lp), 2) if lp else None,
        "unclear_at": [mmss(s["start"]) for s in unclear][:15],
        "catatan": (
            (
                "Whisper cenderung menghapus kata pengisi; hitungan pengisi adalah batas bawah. "
                "unclear_ratio = porsi segmen dengan keyakinan rendah (proksi artikulasi/kualitas audio)."
            )
            if source.startswith("faster")
            else (
                "sherpa-onnx: cap waktu per potongan ±25 s (bukan per kalimat), tanpa skor keyakinan; "
                "WPM saat bicara dan jeda tidak akurat, pakai wpm_overall."
                if source.startswith("sherpa")
                else "Dari subtitle: WPM bergantung pada ketepatan cap waktu subtitle; tidak ada skor keyakinan."
            )
        ),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio")
    ap.add_argument("--from-srt")
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="small", help="ukuran model faster-whisper")
    ap.add_argument(
        "--engine",
        default="auto",
        choices=["auto", "faster-whisper", "sherpa"],
        help="auto: coba faster-whisper (huggingface.co), lalu sherpa-onnx (GitHub)",
    )
    ap.add_argument(
        "--sherpa-dir", default="~/.cache/penilaian-video/sherpa-whisper-small"
    )
    ap.add_argument(
        "--download-model",
        action="store_true",
        help="izinkan unduh model sherpa ±640 MB (jalankan di lingkungan tanpa batas waktu ketat)",
    )
    ap.add_argument("--language", default="id")
    ap.add_argument(
        "--budget",
        type=float,
        default=130,
        help="detik per pemanggilan; jika habis keluar kode 3, jalankan ulang untuk melanjutkan",
    )
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    def status(text):  # ditimpa, tidak dihapus (folder tersambung bisa melarang hapus)
        open(os.path.join(a.out, "transcript_status.txt"), "w").write(text + "\n")

    if a.from_srt:
        segs, source = from_subtitles(a.from_srt)
    elif a.audio:
        segs, source = from_audio(a.audio, a)
        if segs == "PARTIAL":
            status(f"PARTIAL {source}")
            print(
                f"BELUM SELESAI ({source}). Jalankan perintah yang sama lagi untuk melanjutkan."
            )
            sys.exit(3)
    else:
        ap.error("butuh --audio atau --from-srt")

    if segs is None:
        status(f"FAILED {source}")
        print("TRANSKRIP GAGAL:", source, file=sys.stderr)
        sys.exit(2)

    with open(os.path.join(a.out, "transcript.txt"), "w", encoding="utf-8") as fh:
        for s in segs:
            flag = (
                " (?)"
                if s["avg_logprob"] is not None and s["avg_logprob"] < -1.0
                else ""
            )
            fh.write(f"[{mmss(s['start'])}] {s['text']}{flag}\n")
    st = stats(segs, source)
    json.dump(
        st,
        open(os.path.join(a.out, "speech_stats.json"), "w"),
        indent=2,
        ensure_ascii=False,
    )
    status(f"DONE {source}")
    print(json.dumps(st, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
