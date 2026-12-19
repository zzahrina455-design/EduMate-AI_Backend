#!/usr/bin/env python3
"""Siapkan bahan penilaian untuk semua video dalam satu folder, bisa dilanjutkan. Pakai: python3 batch_prepare.py FOLDER_VIDEO [--out FOLDER_VIDEO/_penilaian_video] [--budget 150] [--transcribe] [argumen ketentuan lain diteruskan ke prepare_video.py] - Tiap video mendapat subfolder bernama aman (spasi -> _, tanpa titik/spasi di ujung, karena Windows menolak nama folder yang berakhiran titik). - Video yang status.txt-nya DONE (dan transcript_status.txt DONE bila --transcribe) dilewati, jadi perintah yang sama bisa dijalankan berulang kali sampai semua selesai. Skrip berhenti sendiri sebelum --budget habis (keluar kode 3). - Mencetak tabel status di akhir."""

import argparse
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


def read_status(d, name):
    p = os.path.join(d, name)
    return open(p).read().strip() if os.path.exists(p) else ""


def safe_name(fname):
    stem = os.path.splitext(fname)[0]
    stem = re.sub(r"[^\w\-.]+", "_", stem).strip("._ ")
    return stem or "video"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--out")
    ap.add_argument("--budget", type=float, default=140)
    ap.add_argument("--transcribe", action="store_true")
    ap.add_argument("--model", default="small")
    a, passthru = ap.parse_known_args()
    out = a.out or os.path.join(a.folder, "_penilaian_video")
    os.makedirs(out, exist_ok=True)
    t0 = time.time()
    vids = sorted(
        f
        for f in os.listdir(a.folder)
        if os.path.splitext(f)[1].lower() in EXTS and not f.startswith(".")
    )
    rows, stopped = [], False
    tr_unavailable = None  # alasan, bila mesin transkripsi terbukti tidak tersedia
    for v in vids:
        d = os.path.join(out, safe_name(v))
        left = a.budget - (time.time() - t0)
        prep_done = read_status(d, "status.txt").startswith("DONE")
        tr_done = read_status(d, "transcript_status.txt").startswith("DONE")
        if not prep_done:
            if left < 30:
                stopped = True
                rows.append((v, d, "menunggu"))
                continue
            r = subprocess.run(
                [
                    sys.executable,
                    os.path.join(HERE, "prepare_video.py"),
                    os.path.join(a.folder, v),
                    "--out",
                    d,
                    "--budget",
                    str(max(20, left - 15)),
                ]
                + passthru,
                capture_output=True,
                text=True,
            )
            if r.returncode == 3:
                stopped = True
                rows.append((v, d, "ekstraksi sebagian"))
                continue
            if r.returncode != 0:
                rows.append(
                    (
                        v,
                        d,
                        "GAGAL: " + (r.stderr.strip().splitlines() or ["?"])[-1][:120],
                    )
                )
                continue
        status = "bahan siap"
        if a.transcribe and not tr_done and tr_unavailable:
            status = "bahan siap, transkrip TIDAK TERSEDIA"
        elif a.transcribe and not tr_done:
            left = a.budget - (time.time() - t0)
            if left < 40:
                stopped = True
                rows.append((v, d, "bahan siap, transkrip menunggu"))
                continue
            r = subprocess.run(
                [
                    sys.executable,
                    os.path.join(HERE, "transcribe.py"),
                    "--audio",
                    os.path.join(d, "audio_16k.wav"),
                    "--out",
                    d,
                    "--model",
                    a.model,
                    "--budget",
                    str(max(20, left - 25)),
                ],
                capture_output=True,
                text=True,
            )
            if r.returncode == 3:
                stopped = True
                status = "transkrip sebagian"
            elif r.returncode == 2:
                status = "bahan siap, transkrip TIDAK TERSEDIA"
                tr_unavailable = (
                    read_status(d, "transcript_status.txt")[len("FAILED ") :]
                    or "tidak diketahui"
                )
            elif r.returncode != 0:
                status = "bahan siap, transkrip GAGAL"
            else:
                status = "bahan + transkrip siap"
        elif a.transcribe:
            status = "bahan + transkrip siap"
        rows.append((v, d, status))
    w = max(len(r[0]) for r in rows) if rows else 10
    for v, d, s in rows:
        print(f"{v:<{w}} {s} -> {os.path.basename(d)}")
    if tr_unavailable:
        print(f"\nTranskripsi tidak tersedia: {tr_unavailable}")
    if stopped:
        print("\nBELUM SELESAI. Jalankan perintah yang sama lagi untuk melanjutkan.")
        sys.exit(3)
    print("\nSEMUA SELESAI.")


if __name__ == "__main__":
    main()
