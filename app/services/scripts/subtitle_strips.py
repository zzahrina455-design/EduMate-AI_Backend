#!/usr/bin/env python3
"""Lembar pita subtitle: transkrip cadangan dari teks yang tertanam di video. Banyak video lomba memakai subtitle tertanam (CapCut dsb.) yang berganti tiap 0,5-1 detik. Contact sheet berkala (tiap 3-5 s) melewatkan sebagian besar kata, sedangkan frame penuh tiap 0,5 s terlalu boros. Skrip ini hanya memotong pita bawah layar tempat subtitle berada, tiap --every detik, lalu menyusunnya menjadi gambar bertumpuk bercap waktu. Hasilnya bisa dibaca berurutan untuk menyusun transkrip. Pakai: python3 subtitle_strips.py VIDEO --out DIR [--every 0.5] [--band 0.70,0.97] [--rows 20] [--budget 140] - --band: batas atas dan bawah pita sebagai fraksi tinggi layar. Cek dulu posisi subtitle di contact sheet; video vertikal sering menaruhnya di tengah (mis. 0.55,0.80). - Bisa dilanjutkan: diproses per 30 s video; jika --budget habis keluar kode 3, jalankan ulang perintah yang sama. Status di status.txt dalam folder keluaran. - Pita yang hampir sama dengan sebelumnya dibuang (label 's/d' menunjukkan rentangnya), sehingga satu gambar memuat --rows pita UNIK. Keluaran: DIR/strips_<pita>_<interval>/strip_XX.jpg + index.txt."""

import argparse
import json
import math
import os
import subprocess
import sys
import time


def mmss(t):
    return f"{int(t) // 60:02d}:{t % 60:04.1f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--out", required=True)
    ap.add_argument("--every", type=float, default=0.5)
    ap.add_argument("--band", default="0.70,0.97")
    ap.add_argument("--rows", type=int, default=24)
    ap.add_argument(
        "--min-change",
        type=float,
        default=5.0,
        help="selisih piksel rata-rata minimum (0-255) agar pita dianggap baru",
    )
    ap.add_argument("--budget", type=float, default=140)
    a = ap.parse_args()
    t0 = time.time()
    top, bot = [float(x) for x in a.band.split(",")]
    # Nama folder memuat parameter, supaya menjalankan ulang dengan pita/interval lain
    # tidak mencampur hasil lama (file lama tidak bisa dihapus di folder tersambung).
    tag = f"{top:.2f}-{bot:.2f}_{a.every:g}s".replace(".", "")
    raw = os.path.join(a.out, f"strips_raw_{tag}")
    sdir = os.path.join(a.out, f"strips_{tag}")
    os.makedirs(raw, exist_ok=True)
    os.makedirs(sdir, exist_ok=True)

    def status(s):
        open(os.path.join(sdir, "status.txt"), "w").write(s + "\n")

    dur = float(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                a.video,
            ],
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    seg = 30.0
    nseg = math.ceil(dur / seg)
    fps = 1.0 / a.every
    crop = f"crop=iw:ih*{bot - top:.3f}:0:ih*{top:.3f},scale=900:-2"
    for k in range(nseg):
        mark = os.path.join(raw, f"seg_{k:03d}.json")
        if os.path.exists(mark):
            continue
        if time.time() - t0 > a.budget:
            status(f"PARTIAL {k}/{nseg} segmen")
            print(
                f"BELUM SELESAI: {k}/{nseg} segmen. Jalankan perintah yang sama lagi."
            )
            sys.exit(3)
        start = k * seg
        pat = os.path.join(raw, f"s{k:03d}_%04d.jpg")
        r = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-y",
                "-ss",
                f"{start:.2f}",
                "-t",
                f"{seg:.2f}",
                "-i",
                a.video,
                "-vf",
                f"fps={fps},{crop}",
                "-q:v",
                "5",
                pat,
            ],
            capture_output=True,
            text=True,
        )
        files = sorted(f for f in os.listdir(raw) if f.startswith(f"s{k:03d}_"))
        # fps filter: frame ke-i (1-based) mewakili t ~= start + (i-1)*every
        json.dump(
            {"start": start, "files": files, "ok": r.returncode == 0}, open(mark, "w")
        )

    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        status("DONE tanpa penyusunan (Pillow tidak ada); lihat strips_raw/")
        print("Pillow tidak ada: pita mentah ada di strips_raw/")
        return
    items = []
    for k in range(nseg):
        m = json.load(open(os.path.join(raw, f"seg_{k:03d}.json")))
        for i, f in enumerate(m["files"]):
            items.append((m["start"] + i * a.every, os.path.join(raw, f)))
    # Buang pita yang hampir sama dengan pita sebelumnya (subtitle yang sama masih tampil);
    # simpan rentang waktunya. Ini memangkas jumlah gambar 3-5x tanpa kehilangan kata.
    from PIL import ImageChops, ImageStat

    kept, prev = [], None
    for t, p in items:
        th = Image.open(p).convert("L").resize((160, 16))
        if (
            prev is not None
            and ImageStat.Stat(ImageChops.difference(th, prev)).mean[0] < a.min_change
        ):
            kept[-1][1] = t
            continue
        kept.append([t, t, p])
        prev = th
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 15)
    except Exception:
        font = ImageFont.load_default()
    out_list = []
    for si in range(math.ceil(len(kept) / a.rows)):
        chunk = kept[si * a.rows : (si + 1) * a.rows]
        ims = [Image.open(p).convert("RGB") for _, _, p in chunk]
        h = max(im.height for im in ims)
        lab = 120
        sheet = Image.new("RGB", (lab + 900, len(ims) * (h + 2)), (20, 20, 20))
        d = ImageDraw.Draw(sheet)
        for j, (im, (t, t_end, _)) in enumerate(zip(ims, chunk)):
            y = j * (h + 2)
            sheet.paste(im, (lab, y))
            d.text((6, y + h // 2 - 16), mmss(t), fill=(255, 220, 0), font=font)
            if t_end > t:
                d.text(
                    (6, y + h // 2 + 2),
                    "s/d " + mmss(t_end),
                    fill=(180, 180, 180),
                    font=font,
                )
        name = os.path.join(sdir, f"strip_{si + 1:02d}.jpg")
        sheet.save(name, quality=80)
        out_list.append(
            f"{os.path.basename(name)}: {mmss(chunk[0][0])}-{mmss(chunk[-1][1])}"
        )
    open(os.path.join(sdir, "index.txt"), "w").write("\n".join(out_list) + "\n")
    status(f"DONE {len(items)} pita -> {len(kept)} unik, {len(out_list)} gambar")
    print("\n".join(out_list))


if __name__ == "__main__":
    main()
