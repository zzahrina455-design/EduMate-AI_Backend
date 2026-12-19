#!/usr/bin/env python3
"""Ubah satu video menjadi bahan yang bisa dinilai Claude. Claude tidak bisa menonton video. Skrip ini memecahnya menjadi: metadata.json durasi, resolusi, orientasi, codec, ukuran compliance.json cek ketentuan teknis (durasi, resolusi, format, nama file) sheets/*.jpg contact sheet: frame berkala bercap waktu (untuk dilihat) visual_change.json porsi frame berurutan yang berubah, tampilan statis terpanjang audio_stats.json loudness (LUFS), true peak, porsi hening, jeda terpanjang audio_16k.wav audio mono 16 kHz untuk transcribe.py summary.md ringkasan semua angka di atas Pakai: python3 prepare_video.py VIDEO --out DIR [--interval 5] [--min-dur 180] [--max-dur 300] [--min-short-side 720] [--formats mp4] [--name-pattern '^INOTECH2026_[^_]+_[^_.]+\\.[A-Za-z0-9]+$'] Butuh ffmpeg/ffprobe; Pillow opsional (tanpa Pillow, sheet dibuat oleh ffmpeg). Frame diambil dengan seek per titik (cepat: ~10-60 s per video). Skrip bisa dilanjutkan: bila --budget habis keluar kode 3; jalankan ulang perintah yang sama. Status ada di status.txt: RUNNING / PARTIAL ... / DONE / ERROR ..."""

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time


def run(cmd, timeout=None):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def set_status(out, text):
    with open(os.path.join(out, "status.txt"), "w") as fh:
        fh.write(text + "\n")


def mmss(t):
    t = max(0, int(round(t)))
    return f"{t // 60:02d}:{t % 60:02d}"


def probe(path):
    r = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            path,
        ]
    )
    if r.returncode != 0:
        raise SystemExit(f"ffprobe gagal: {r.stderr.strip()}")
    info = json.loads(r.stdout)
    fmt = info.get("format", {})
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    a = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    rotation = 0
    if v:
        for sd in v.get("side_data_list", []) or []:
            if "rotation" in sd:
                rotation = int(float(sd["rotation"]))
        tag_rot = (v.get("tags") or {}).get("rotate")
        if tag_rot:
            rotation = int(tag_rot)
    w, h = (v.get("width"), v.get("height")) if v else (None, None)
    if v and abs(rotation) in (90, 270):
        w, h = h, w  # ukuran tampilan setelah rotasi
    fps = None
    if v and v.get("avg_frame_rate", "0/0") != "0/0":
        n, d = v["avg_frame_rate"].split("/")
        fps = round(float(n) / float(d), 2) if float(d) else None
    duration = float(fmt.get("duration") or (v or {}).get("duration") or 0)
    return {
        "file": os.path.basename(path),
        "ext": os.path.splitext(path)[1].lower().lstrip("."),
        "size_mb": round(int(fmt.get("size", 0)) / 1e6, 1),
        "duration_s": round(duration, 1),
        "duration_mmss": mmss(duration),
        "display_width": w,
        "display_height": h,
        "orientation": (None if not w else "portrait" if h > w else "landscape"),
        "short_side": min(w, h) if w else None,
        "rotation": rotation,
        "fps": fps,
        "video_codec": v.get("codec_name") if v else None,
        "audio_streams": len(a),
        "audio_codec": a[0].get("codec_name") if a else None,
        "bitrate_kbps": (
            round(int(fmt.get("bit_rate", 0)) / 1000) if fmt.get("bit_rate") else None
        ),
    }


def compliance(meta, args):
    checks = []

    def add(name, ok, detail):
        checks.append(
            {"cek": name, "status": "OK" if ok else "TIDAK SESUAI", "detail": detail}
        )

    d = meta["duration_s"]
    add(
        "Durasi",
        args.min_dur <= d <= args.max_dur,
        f"{meta['duration_mmss']} (ketentuan {mmss(args.min_dur)}-{mmss(args.max_dur)}; "
        "ketentuan biasanya tidak menghitung intro/outro, jadi juri perlu memastikan sendiri)",
    )
    ss = meta["short_side"] or 0
    add(
        "Resolusi",
        ss >= args.min_short_side,
        f"{meta['display_width']}x{meta['display_height']} ({meta['orientation']}), "
        f"sisi pendek {ss}px (min {args.min_short_side}px)",
    )
    fmts = [f.strip().lower() for f in args.formats.split(",")]
    add(
        "Format file",
        meta["ext"] in fmts,
        f".{meta['ext']} (diminta: {', '.join(fmts)})",
    )
    if args.name_pattern:
        add(
            "Nama file",
            bool(re.search(args.name_pattern, meta["file"])),
            f"'{meta['file']}' vs pola {args.name_pattern}",
        )
    add("Ada audio", meta["audio_streams"] > 0, f"{meta['audio_streams']} stream audio")
    if meta["audio_streams"] > 1:
        checks.append(
            {
                "cek": "Stream audio ganda",
                "status": "CATATAN",
                "detail": "Lebih dari 1 stream audio; analisis memakai stream pertama.",
            }
        )
    return checks


def extract_frames(path, out, interval, duration, deadline):
    """Ambil frame pada t = interval/2, 3*interval/2, ... dengan seek per titik. Seek per titik jauh lebih cepat daripada decode seluruh video (puluhan detik vs beberapa menit untuk 1080p di 2 CPU) dan bisa dilanjutkan: frame yang sudah ada dilewati, jadi pemanggilan ulang meneruskan pekerjaan."""
    fdir = os.path.join(out, "frames")
    os.makedirs(fdir, exist_ok=True)
    stamps, t = [], interval / 2
    while t < duration - 0.3:
        stamps.append(round(t, 2))
        t += interval
    if not stamps:
        stamps = [duration / 2]
    frames = []
    for i, ts in enumerate(stamps):
        name = f"f_{i + 1:04d}.jpg"
        fp = os.path.join(fdir, name)
        if not os.path.exists(fp):
            if time.time() > deadline:
                return fdir, frames, stamps[: len(frames)], False
            r = run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostdin",
                    "-y",
                    "-ss",
                    f"{ts:.2f}",
                    "-i",
                    path,
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=480:-2",
                    "-q:v",
                    "4",
                    fp,
                ]
            )
            if r.returncode != 0 or not os.path.exists(fp):
                continue  # frame rusak di titik ini; lewati, jangan gagalkan semuanya
        frames.append(name)
    stamps = [stamps[int(f[2:6]) - 1] for f in frames]
    return fdir, frames, stamps, True


def visual_change(fdir, frames, stamps, duration):
    """Proksi laju perubahan visual dari selisih frame berurutan (tanpa decode penuh). 'Berubah' = rata-rata selisih piksel abu-abu 64x36 > 12 (skala 0-255). Runtun frame yang hampir sama = shot/slide statis."""
    try:
        from PIL import Image, ImageChops, ImageStat
    except ImportError:
        return {"catatan": "Pillow tidak ada; metrik perubahan visual dilewati."}
    prev, changes, static_runs, run_start = None, [], [], None
    for f, t in zip(frames, stamps):
        im = Image.open(os.path.join(fdir, f)).convert("L").resize((64, 36))
        if prev is not None:
            diff = ImageStat.Stat(ImageChops.difference(im, prev)).mean[0]
            changed = diff > 12
            changes.append(changed)
            if not changed and run_start is None:
                run_start = t_prev
            if changed and run_start is not None:
                static_runs.append((run_start, t_prev))
                run_start = None
        prev, t_prev = im, t
    if run_start is not None:
        static_runs.append((run_start, t_prev))
    longest = max(static_runs, key=lambda r: r[1] - r[0]) if static_runs else None
    return {
        "frames_compared": len(changes),
        "changed_ratio": round(sum(changes) / len(changes), 2) if changes else None,
        "longest_static_s": round(longest[1] - longest[0], 1) if longest else 0,
        "longest_static_range": (
            f"{mmss(longest[0])}-{mmss(longest[1])}" if longest else None
        ),
        "static_runs_over_30s": [
            f"{mmss(a)}-{mmss(b)}" for a, b in static_runs if b - a >= 30
        ],
        "catatan": "Dihitung dari frame berkala, bukan deteksi potongan per frame; "
        "perubahan cepat di antara dua sampel tidak terlihat.",
    }


def make_sheets(fdir, frames, stamps, out, cols=4, rows=3):
    sdir = os.path.join(out, "sheets")
    os.makedirs(sdir, exist_ok=True)
    per = cols * rows
    sheets = []
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        Image = None
    for si in range(math.ceil(len(frames) / per)):
        chunk = list(zip(frames, stamps))[si * per : (si + 1) * per]
        name = os.path.join(sdir, f"sheet_{si + 1:02d}.jpg")
        if Image is None:
            # Cadangan tanpa Pillow: gabungkan memakai ffmpeg tile (tanpa label waktu).
            import tempfile

            lst = os.path.join(tempfile.gettempdir(), f"_list_{os.getpid()}_{si}.txt")
            with open(lst, "w") as fh:
                for f, _ in chunk:
                    fh.write(f"file '{os.path.join(fdir, f)}'\n")
            run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    lst,
                    "-vf",
                    f"scale=480:270:force_original_aspect_ratio=decrease,"
                    f"pad=480:270:(ow-iw)/2:(oh-ih)/2,tile={cols}x{rows}",
                    "-frames:v",
                    "1",
                    name,
                ]
            )
            os.remove(lst)
        else:
            ims = [Image.open(os.path.join(fdir, f)).convert("RGB") for f, _ in chunk]
            cw, ch = 480, 270
            sheet = Image.new("RGB", (cols * cw, rows * (ch + 22)), (24, 24, 24))
            d = ImageDraw.Draw(sheet)
            try:
                font = ImageFont.truetype("DejaVuSans-Bold.ttf", 16)
            except Exception:
                font = ImageFont.load_default()
            for i, (im, (_, t)) in enumerate(zip(ims, chunk)):
                im.thumbnail((cw, ch))
                x, y = (i % cols) * cw, (i // cols) * (ch + 22)
                sheet.paste(
                    im, (x + (cw - im.width) // 2, y + 22 + (ch - im.height) // 2)
                )
                d.text(
                    (x + 6, y + 3),
                    f"#{si * per + i + 1} {mmss(t)}",
                    fill=(255, 220, 0),
                    font=font,
                )
            sheet.save(name, quality=80)
        sheets.append(
            {
                "sheet": os.path.basename(name),
                "range": f"{mmss(chunk[0][1])}-{mmss(chunk[-1][1])}",
            }
        )
    return sheets


def audio_analysis(path, out):
    wav = os.path.join(out, "audio_16k.wav")
    # Langkah 1: statistik (loudness, hening, level). Langkah 2: WAV mono 16 kHz.
    r = run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-y",
            "-i",
            path,
            "-vn",
            "-map",
            "0:a:0",
            "-af",
            "ebur128=peak=true,silencedetect=n=-40dB:d=1.5,astats=metadata=0",
            "-f",
            "null",
            "-",
        ]
    )
    err = r.stderr
    run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-y",
            "-i",
            path,
            "-vn",
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "16000",
            wav,
        ]
    )

    def last(pattern, cast=float):
        m = re.findall(pattern, err)
        return cast(m[-1]) if m else None

    starts = [float(x) for x in re.findall(r"silence_start: (-?[0-9.]+)", err)]
    durs = [float(x) for x in re.findall(r"silence_duration: ([0-9.]+)", err)]
    stats = {
        "integrated_lufs": last(r"I:\s+(-?[0-9.]+) LUFS"),
        "loudness_range_lu": last(r"LRA:\s+([0-9.]+) LU"),
        "true_peak_dbfs": last(r"Peak:\s+(-?[0-9.inf]+) dBFS"),
        "rms_level_db": last(r"RMS level dB: (-?[0-9.inf]+)"),
        "noise_floor_db": last(r"Noise floor dB: (-?[0-9.inf]+)"),
        "silence_total_s": round(sum(durs), 1),
        "silence_segments": len(durs),
        "longest_silence_s": round(max(durs), 1) if durs else 0,
        "longest_silence_at": mmss(starts[durs.index(max(durs))]) if durs else None,
        "wav": os.path.basename(wav) if os.path.exists(wav) else None,
    }
    notes = []
    L = stats["integrated_lufs"]
    if L is not None:
        if L < -26:
            notes.append(f"Suara terlalu pelan ({L} LUFS; acuan web -14 s/d -18).")
        elif L > -10:
            notes.append(f"Suara sangat keras ({L} LUFS); periksa distorsi.")
    tp = stats["true_peak_dbfs"]
    if tp is not None and tp > -0.5:
        notes.append(f"True peak {tp} dBFS: risiko clipping/pecah.")
    for k in ("noise_floor_db", "rms_level_db"):
        if isinstance(stats[k], float):
            stats[k] = round(stats[k], 1)
    if stats["silence_segments"] == 0:
        notes.append(
            "Tidak ada jeda hening sama sekali (< -40 dB, >= 1,5 s): kemungkinan ada musik/"
            "suara latar terus-menerus. Juri perlu memeriksa hak cipta musik dan apakah "
            "musik menutupi suara."
        )
    if stats["longest_silence_s"] and stats["longest_silence_s"] >= 4:
        notes.append(
            f"Jeda hening {stats['longest_silence_s']} s di {stats['longest_silence_at']}."
        )
    stats["catatan_otomatis"] = notes
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--out", required=True)
    ap.add_argument(
        "--interval", type=float, default=0, help="detik antar frame (0 = otomatis)"
    )
    ap.add_argument("--min-dur", type=float, default=180)
    ap.add_argument("--max-dur", type=float, default=300)
    ap.add_argument("--min-short-side", type=int, default=720)
    ap.add_argument("--formats", default="mp4")
    ap.add_argument(
        "--name-pattern", default=r"^INOTECH2026_[^_]+_[^_.]+\.[A-Za-z0-9]+$"
    )
    ap.add_argument("--skip-audio", action="store_true")
    ap.add_argument(
        "--budget",
        type=float,
        default=140,
        help="detik maksimum per pemanggilan; jika habis, keluar dengan kode 3 "
        "dan pemanggilan berikutnya melanjutkan (default 140, aman untuk shell 180 s)",
    )
    args = ap.parse_args()

    out = args.out
    os.makedirs(out, exist_ok=True)
    # Penanda status ditimpa, tidak pernah dihapus: folder pengguna yang tersambung
    # sering tidak mengizinkan penghapusan file.
    set_status(out, "RUNNING")
    t0 = time.time()
    deadline = t0 + args.budget
    try:
        meta = probe(args.video)
        json.dump(meta, open(os.path.join(out, "metadata.json"), "w"), indent=2)
        comp = compliance(meta, args)
        json.dump(
            comp,
            open(os.path.join(out, "compliance.json"), "w"),
            indent=2,
            ensure_ascii=False,
        )

        dur = meta["duration_s"] or 1
        interval = args.interval or max(3.0, min(10.0, round(dur / 60.0)))
        fdir, frames, stamps, complete = extract_frames(
            args.video, out, interval, dur, deadline
        )
        if not complete:
            set_status(out, f"PARTIAL {len(frames)} frame selesai")
            print(
                f"BELUM SELESAI: {len(frames)} frame. Jalankan perintah yang sama lagi untuk melanjutkan."
            )
            sys.exit(3)
        sheets = make_sheets(fdir, frames, stamps, out)
        vis = visual_change(fdir, frames, stamps, dur)
        json.dump(
            vis,
            open(os.path.join(out, "visual_change.json"), "w"),
            indent=2,
            ensure_ascii=False,
        )

        apath = os.path.join(out, "audio_stats.json")
        if os.path.exists(apath) and os.path.exists(os.path.join(out, "audio_16k.wav")):
            astats = json.load(open(apath))
        else:
            astats = (
                {}
                if args.skip_audio or meta["audio_streams"] == 0
                else audio_analysis(args.video, out)
            )
            json.dump(astats, open(apath, "w"), indent=2, ensure_ascii=False)

        lines = [
            f"# Ringkasan teknis: {meta['file']}",
            "",
            f"- Durasi {meta['duration_mmss']}, {meta['display_width']}x{meta['display_height']} "
            f"{meta['orientation']}, {meta['fps']} fps, {meta['video_codec']}/{meta['audio_codec']}, "
            f"{meta['size_mb']} MB",
            f"- Frame tiap {interval:g} s -> {len(frames)} frame dalam {len(sheets)} contact sheet",
            f"- Perubahan visual: {vis.get('changed_ratio')} dari pasangan frame berurutan berubah; "
            f"tampilan statis terpanjang {vis.get('longest_static_s')} s ({vis.get('longest_static_range')})",
            "",
            "## Kepatuhan teknis",
            "",
        ]
        lines += [f"- [{c['status']}] {c['cek']}: {c['detail']}" for c in comp]
        if astats:
            lines += [
                "",
                "## Audio",
                "",
                f"- Loudness {astats['integrated_lufs']} LUFS, LRA {astats['loudness_range_lu']} LU, "
                f"true peak {astats['true_peak_dbfs']} dBFS, noise floor {astats['noise_floor_db']} dB",
                f"- Hening total {astats['silence_total_s']} s dalam {astats['silence_segments']} segmen; "
                f"terpanjang {astats['longest_silence_s']} s di {astats['longest_silence_at']}",
            ]
            lines += [f"- {n}" for n in astats["catatan_otomatis"]]
        lines += ["", "## Contact sheet", ""] + [
            f"- {s['sheet']}: {s['range']}" for s in sheets
        ]
        lines += ["", f"_Diproses dalam {time.time() - t0:.0f} s_"]
        open(os.path.join(out, "summary.md"), "w").write("\n".join(lines) + "\n")
        set_status(out, "DONE")
        print("\n".join(lines))
    except (
        BaseException
    ) as e:  # tulis penanda gagal agar pemanggil di latar belakang tahu
        if not (isinstance(e, SystemExit) and e.code == 3):
            set_status(out, f"ERROR {type(e).__name__}: {e}")
        raise


if __name__ == "__main__":
    main()
