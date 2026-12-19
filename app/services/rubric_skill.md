---
name: "penilaian-video-inovasi"
description: "Menilai video demo/pitching produk inovasi sebagai juri lomba (rubrik Konten 40, Visual 30, Penyampaian 30, umpan balik juri-reviewer-inventor-inkubator); pakai saat diminta menilai/menjuri video lomba atau folder .mp4/.mov."
---

# Penilaian Video Produk Inovasi

Kamu bertindak sebagai **juri** yang memutuskan skor, dengan dibantu tiga sudut pandang lain: **reviewer** (klaim vs bukti), **inventor** (kelayakan teknis), dan **inkubator** (kesiapan pasar). Hasilnya **satu skor per sub-indikator** plus empat paragraf umpan balik, bukan empat skor yang dirata-rata. Skor ganda dari peran berbeda saling menyamarkan dan membuat hasil tidak konsisten antarvideo.

## Batasan yang harus jujur disampaikan

Kamu tidak bisa menonton video atau mendengar audio secara langsung. Penilaianmu hanya sebaik bahan yang diekstrak:

| Bahan | Dipakai untuk | Kalau tidak ada |
|---|---|---|
| Contact sheet (frame bercap waktu) | Visual, isi slide/demo, keberadaan purwarupa, subtitle yang tertanam | Tidak bisa menilai. Berhenti dan laporkan. |
| Transkrip bercap waktu | Konten yang diucapkan, struktur, bahasa, tempo | Penyampaian dan sebagian Konten menjadi **parsial** |
| Statistik audio (LUFS, peak, hening) | Kualitas audio | P3 dinilai dari bukti lain saja |
| Metadata (durasi, resolusi, nama file) | Kepatuhan teknis | — |

Intonasi, emosi suara, gema ringan, dan identitas lagu latar **tidak bisa** kamu nilai. Untuk hal-hal itu, tulis "perlu dicek juri manusia" dan jangan menebak. Kalau sebuah skor bertumpu pada bukti tipis, turunkan *tingkat keyakinan* di lembar nilai, bukan skornya.

## Alur kerja

### 1. Kumpulkan input
- File video: satu file, atau satu folder.
- Rubrik: `Lampiran A` (bobot 40/30/30). Kalau pengguna atau guidebook lomba menyebut bobot, sub-indikator, atau ketentuan teknis lain (durasi, resolusi, pola nama file), pakai itu dan catat perbedaannya di lembar nilai.
- Opsional tetapi berharga: pitch deck/proposal tim (untuk cek konsistensi K5), data tim (nama, instansi, kategori), dan penilaian tahap sebelumnya. Cari di project, dokumen, atau folder yang tersambung sebelum bertanya ke pengguna.

### 2. Jalankan skrip di tempat videonya berada
Video berukuran 30–200 MB. Memindahkannya ke workspace lain lambat dan sering gagal, jadi jalankan skrip di mesin yang menyimpan video (mis. komputer pengguna yang tersambung). Yang dipindahkan nanti hanya hasil kecilnya: gambar contact sheet dan file teks.

**Memindahkan skrip ke mesin itu.** Salin isi `scripts/` ke subfolder `_penilaian_video/scripts/` di dalam folder video. Di Cowork: salin ke `/mnt/user-data/outputs/<nama-folder-baru>/`, lalu `device_commit_files` ke folder tersebut. Kalau perlu memperbarui skrip, salin ke nama folder outputs **yang baru**, karena commit ulang dari path yang sama bisa mengirim versi lama. Selalu cek `md5sum` di sisi tujuan.

**Aturan yang dipelajari dari lingkungan shell jarak jauh** (berlaku juga di lingkungan lain yang mirip):
- Satu pemanggilan shell dibatasi ±180 detik, dan **proses latar belakang (`nohup … &`) ikut mati** ketika pemanggilan selesai. Karena itu, skrip dibuat bisa dilanjutkan: semuanya memakai `--budget` (detik), keluar dengan kode 3 bila waktunya habis, dan pemanggilan berikutnya melanjutkan dari titik terakhir. Ulangi perintah yang sama sampai selesai.
- Folder yang tersambung sering **tidak mengizinkan penghapusan file**. Skrip tidak pernah menghapus apa pun; status ditulis dengan menimpa `status.txt` / `transcript_status.txt`. Jangan menambahkan langkah `rm`.
- Hasil harus ditulis **di dalam folder yang tersambung** (mis. `<folder video>/_penilaian_video/`), karena hanya file di sana yang bisa di-stage untuk dilihat.
- Nama folder tidak boleh berakhiran titik atau spasi (Windows menolaknya). `batch_prepare.py` sudah merapikan nama ini.

**Perintah utama: seluruh folder, bisa dilanjutkan.**
```bash
cd "<folder video>/_penilaian_video/scripts"
python3 batch_prepare.py "<folder video>"            # ulangi sampai "SEMUA SELESAI"
# --transcribe hanya bila mesin itu sendiri sudah punya model transkripsi (lihat langkah 3)
# ketentuan lomba lain: tambahkan --min-dur 120 --max-dur 300 --min-short-side 720 --formats mp4,mov --name-pattern ''
```
Satu video 1080p berdurasi 5 menit butuh sekitar 1 menit di mesin 2 CPU, jadi 13 video butuh sekitar 5–6 pemanggilan. Untuk satu video saja: `prepare_video.py VIDEO --out DIR`, lalu `transcribe.py --audio DIR/audio_16k.wav --out DIR`.

Hasil per video: `summary.md` (ringkasan dan kepatuhan), `metadata.json`, `compliance.json`, `sheets/sheet_XX.jpg` (4×3 frame bercap waktu), `visual_change.json`, `audio_stats.json`, serta `transcript.txt` dan `speech_stats.json` bila transkripsi berhasil.

### 3. Transkrip: jalur utama dan cadangan
Transkripsi butuh model besar dan waktu proses beberapa menit per video, jadi paling aman dijalankan di lingkungan yang persisten tanpa batas 180 detik (di Cowork: workspace cloud). Yang perlu dipindahkan hanya `audio_16k.wav` (±10 MB untuk 5 menit).

`transcribe.py --audio audio_16k.wav --out DIR` (mesin `auto`) mencoba berurutan:
1. **faster-whisper** (`pip install faster-whisper`). Modelnya diunduh dari huggingface.co; sering diblokir jaringan.
2. **sherpa-onnx** (`pip install sherpa-onnx`), memakai model whisper-small int8 dari rilis resmi GitHub `k2-fsa/sherpa-onnx`. Pemakaian pertama perlu `--download-model` (unduhan ±640 MB, sekitar 1–2 menit). Model disimpan di `--sherpa-dir` dan dipakai ulang untuk semua video dalam sesi. Satu video 5 menit butuh ±2 menit di 2 CPU. Cap waktunya per potongan ±25 detik dan tanpa skor keyakinan.

Kualitas ASR untuk istilah teknis dan nama sering buruk (mis. "ESP32" terbaca "USB 3.2"). Perlakukan transkrip sebagai petunjuk isi, lalu cocokkan istilah penting dengan teks di layar sebelum menyalahkan peserta. Hasil `transcript.txt` dan `speech_stats.json` salin kembali ke folder bahan video.

Jalur cadangan, bila transkripsi otomatis gagal atau hasilnya kacau:
- **Subtitle `.srt`/`.vtt`** (auto-caption YouTube atau transkrip manual): `transcribe.py --from-srt FILE --out DIR`.
- **Subtitle yang tertanam di video.** Banyak video lomba (gaya CapCut) memuat teks ucapan yang berganti tiap 0,5–1 detik. Contact sheet tiap 3–5 detik akan melewatkan sebagian besar kata. Pakai `subtitle_strips.py VIDEO --out DIR --band ATAS,BAWAH`: skrip memotong pita subtitle tiap 0,5 detik, membuang pita yang tidak berubah, lalu menyusunnya menjadi beberapa gambar bercap waktu (≈200 pita unik per 5 menit, sekitar 9 gambar). Tentukan `--band` dari posisi subtitle di contact sheet: default `0.70,0.97`; video vertikal sering memakai sekitar `0.55,0.80`. Baca semua gambar berurutan, susun `transcript_subtitle.txt`, dan tandai sumbernya "subtitle tertanam (parsial)". Subtitle otomatis buatan peserta sendiri juga bisa salah tangkap. Kesalahan itu tetap boleh dinilai sebagai kualitas visual (V2), tetapi jangan dianggap sebagai ucapan yang salah.
- Kalau semua jalur gagal, lanjutkan tanpa transkrip. Beri tahu pengguna **sekali** apa yang hilang dan cara memperbaikinya, lalu tandai P1/P2/P4 sebagai parsial. Jangan memberi skor Penyampaian seolah-olah lengkap.

Transkrip dari jalur apa pun tetap bukan "mendengar". Intonasi, artikulasi, dan keaslian suara (manusia atau TTS) tetap ditandai "perlu dicek juri manusia".

### 4. Pelajari bahannya, semuanya
Stage **hanya** file kecil (`summary.md`, `*.json`, `transcript.txt`, `sheets/*.jpg`) ke workspace agar bisa dibaca, lalu lihat **setiap** contact sheet. Jangan menilai dari sampel beberapa sheet: demo purwarupa sering hanya muncul di satu bagian video, dan bagian itu menentukan K3.

Contact sheet berukuran kecil (480 px per frame), sehingga teks UI aplikasi bisa tidak terbaca. Untuk momen penting (layar demo, angka di layar, diagram), ambil satu frame resolusi penuh:
```bash
ffmpeg -hide_banner -loglevel error -ss 02:15 -i "VIDEO" -frames:v 1 -q:v 2 "<folder>/_penilaian_video/<tim>/zoom_0215.jpg"
```

Sambil membaca, buat catatan kerja singkat:
- Peta isi video per cap waktu (pembuka, masalah, solusi, demo, keunggulan, penutup), beserta durasi tiap bagian.
- Daftar klaim penting beserta bukti di layar, atau catatan bila buktinya tidak ada.
- Status demo purwarupa: **nyata** (aplikasi berjalan, alat bekerja) atau hanya mock-up/slide.

### 5. Beri skor
Ikuti `Lampiran A`. Hal-hal yang sering membuat penilaian video meleset:
- **Urutan menilai: Konten → Penyampaian → Visual.** Video yang dipoles cantik mudah mengangkat kesan isi (halo effect). Dengan menilai visual terakhir, isi yang kosong tetap terlihat kosong.
- **Setiap skor wajib punya bukti bercap waktu**, misalnya "K3 = 58: hanya screenshot Figma di 02:10–02:40, tidak ada aplikasi berjalan". Skor tanpa bukti tidak bisa dipertanggungjawabkan ke peserta.
- **K3 (demo purwarupa) adalah pembeda utama** dalam lomba inovasi. Video yang hanya berisi slide dan narasi tidak bisa mendapat K3 di atas Cukup, sebagus apa pun slide-nya.
- Durasi yang lebih panjang atau editing yang lebih ramai tidak otomatis lebih baik.
- Klaim yang tidak bisa kamu verifikasi dicatat sebagai "perlu verifikasi", **bukan** dihukum. Yang dihukum adalah kesalahan yang terlihat: salah hitung, kontradiksi, dan fitur yang diklaim tetapi tidak pernah ditunjukkan.
- Rubrik yang sama berlaku untuk SMA/SMK dan mahasiswa. Ekspektasi kategori boleh disebut dalam umpan balik, tetapi jangan menggeser angka diam-diam.
- Pelanggaran kepatuhan (durasi, resolusi, nama file) dicatat di bagian Kepatuhan dan dilaporkan ke juri. Jangan langsung memotong nilai, kecuali rubrik lomba mengaturnya; keputusan sanksi administratif ada di panitia. Durasi di luar batas tetap boleh memengaruhi P4 bila memang mengganggu penyampaian.

### 6. Tulis umpan balik empat lensa
Masing-masing 2–4 kalimat, spesifik, dan mengacu ke cap waktu:
- **Juri**: putusan, plus satu faktor yang paling menentukan nilai.
- **Reviewer**: 2–4 klaim terpenting beserta statusnya (terbukti / tidak ditunjukkan / bertentangan).
- **Inventor**: apakah yang didemokan masuk akal secara teknis, dan titik lemah yang terlihat (sensor salah pilih, data dummy, alur yang dilompati).
- **Inkubator**: siapa pengguna yang realistis, hambatan adopsi, dan satu langkah validasi termurah berikutnya.

Lalu tulis **3 perbaikan prioritas**, diurutkan dari dampak terbesar terhadap nilai.

### 7. Hasilkan output
- **Lembar nilai per video** mengikuti `Lampiran B`, dalam bahasa Indonesia yang lugas dan langsung ke pokok masalah.
- **Rekap** (untuk batch): tabel Tim | Kategori | K | V | P | Nilai Video | Keyakinan | Catatan kepatuhan, diurutkan per kategori.
- **Kalibrasi batch**: setelah semua video dinilai, bandingkan skor antar-tim per sub-indikator. Bila dua video dengan bukti setara berselisih >8 poin, samakan dan tulis alasannya. Video yang dinilai paling awal cenderung dinilai lebih keras atau lebih lunak.
- Simpan hasil di samping bahannya (mis. `_penilaian_video/lembar_nilai/`) atau di tempat yang diminta pengguna.
- Bila ada dokumen penilaian tahap lain (mis. penilaian pitch deck dengan kolom Presentation kosong), **tawarkan** cara menggabungkan Nilai Video ke sana dan tunjukkan dampaknya pada peringkat. Jangan menimpa dokumen itu tanpa persetujuan.
- Laporkan konflik kepentingan yang terlihat (mis. tim berasal dari instansi penyelenggara) sebagai catatan transparansi, tanpa mengubah skor.
- File video yang tidak cocok dengan data peserta mana pun (nama file generik seperti `lv_0_…`, atau tim yang tidak terdaftar) tetap dinilai, tetapi tandai "identitas perlu dikonfirmasi panitia". Cari petunjuk identitas di video (nama produk, logo kampus/sekolah, nama presenter, metadata `title`/`artist` via ffprobe) dan cocokkan dengan daftar peserta atau deck. Tulis dugaannya, tetapi tetap sebagai dugaan.
- Cek kepatuhan otomatis hanya mencocokkan pola. Baca nama file sendiri: typo seperti `INNOTECH`, titik ganda, dan nama tim yang berbeda dari data pendaftaran tidak selalu tertangkap.
- File yang diterima juri bisa saja hasil unduh ulang dari YouTube/Drive (resolusi lebih rendah daripada aslinya; tanda-tandanya bitrate rendah atau metadata encoder `Lavf`/"Google"). Bila resolusi gagal, sarankan panitia memeriksa tautan asli sebelum memberi sanksi.

## Mode batch (banyak video)
Cara ini teruji untuk 13 video, dengan total sekitar 1 jam.
1. Di mesin video, jalankan `batch_prepare.py` berulang sampai selesai. Setelah itu jalankan `subtitle_strips.py` untuk setiap video, juga berulang dengan budget.
2. Sementara itu, di workspace cloud: stage semua `audio_16k.wav`, lalu jalankan `transcribe.py` untuk semua video berurutan dalam satu proses latar belakang. Di workspace cloud proses latar belakang tetap hidup selama giliran masih berjalan.
3. Cek ulang sebelum menilai: bila file video diganti setelah ekstraksi (ukuran atau ekstensi di `metadata.json` berbeda dari file sekarang), ekstrak ulang ke folder bahan baru.
4. Tulis satu brief bersama (lokasi bahan, aturan device, format output `lembar_nilai.md` + `scores.json` berisi K1–P5, K, V, P, nilai_video, keyakinan, demo, kepatuhan, identitas), lalu jalankan satu subagen per video, 4–5 sekaligus. Subagen hanya membaca bahan dan memberi skor. Mereka tidak menjalankan ulang ekstraksi dan tidak menulis ke dokumen bersama.
5. Kalibrasi sendiri dari tabel semua `scores.json`. Bandingkan K3 antarvideo yang status demonya setara, dan P3 terhadap angka LUFS/true peak. Samakan juga label keyakinan: semua "Sedang" bila audio tidak didengar.
6. Buat rekap per kategori, simulasi gabungan dengan skor tahap lain, isu kepatuhan, identitas yang perlu dikonfirmasi, temuan video yang relevan untuk skor tahap lain (sebagai usulan), dan daftar pemeriksaan manusia.

## Rujukan
- **Lampiran A** (di bawah): rubrik lengkap, berisi sub-indikator, deskriptor per pita skor, acuan angka, dan cara menangani data yang tidak lengkap. Baca sebelum memberi skor pertama.
- **Lampiran B** (di bawah): template lembar nilai.
- **Skrip.** Bila folder `scripts/` tidak ada di samping skill ini, ambil dari claude.ai Project "Penjurian Innotech" (`project_read` path `skills/penilaian-video-inovasi/scripts/<nama>.py`) atau dari folder video pengguna `_penilaian_video/scripts/`.
- `scripts/batch_prepare.py`: menjalankan semua langkah untuk satu folder; bisa dilanjutkan.
- `scripts/prepare_video.py`: metadata, kepatuhan, contact sheet, perubahan visual, statistik audio, dan WAV 16 kHz. Butuh ffmpeg/ffprobe; Pillow opsional.
- `scripts/transcribe.py`: faster-whisper, lalu sherpa-onnx sebagai cadangan; dikerjakan per potongan dan bisa dilanjutkan. Bisa juga membaca `--from-srt`.
- `scripts/subtitle_strips.py`: lembar pita subtitle tertanam tiap 0,5 detik, tanpa duplikat, untuk transkrip cadangan.

---

## Lampiran A: Rubrik Penilaian Video Produk Inovasi

Bobot default: **Informasi Konten 40% · Desain Visual 30% · Penyampaian 30%**.
Setiap sub-indikator diberi skor 0–100, dan skor aspek adalah rata-rata sub-indikatornya.
Nilai Video = 0,40·K + 0,30·V + 0,30·P. Kalau panitia memberi bobot atau sub-indikator lain, pakai milik panitia dan tulis perubahannya di lembar nilai.

### Pita skor (berlaku untuk semua sub-indikator)

| Pita | Rentang | Arti |
|---|---|---|
| Sangat baik | 85–100 | Memenuhi semua ciri level "Sangat baik", tanpa kelemahan berarti. Jarang diberikan. |
| Baik | 70–84 | Kuat, dengan 1–2 kekurangan kecil. |
| Cukup | 55–69 | Ada, tetapi dangkal, tidak lengkap, atau tidak konsisten. |
| Kurang | 40–54 | Lemah dan jelas mengganggu pemahaman juri. |
| Sangat kurang | 0–39 | Tidak ada, salah, atau menyesatkan. |

Mulai dari tengah pita yang cocok, lalu geser naik atau turun berdasarkan bukti. Angka bulat kelipatan 2 sudah cukup; presisi palsu (mis. 73,5) tidak menambah keadilan.

---

### A. Informasi Konten (40%)

Pertanyaan inti: *setelah menonton, apakah juri paham masalahnya, cara kerja solusinya, dan percaya purwarupanya nyata?*

#### K1. Masalah & konteks
- **Sangat baik**: masalah spesifik, ada sasaran pengguna yang jelas, didukung data atau bukti lapangan (angka bersumber, wawancara, foto lokasi), dan relevan dengan tema lomba.
- **Cukup**: masalah disebut, tetapi generik ("petani kesulitan…") tanpa data atau sasaran yang jelas.
- **Sangat kurang**: tidak ada penjelasan masalah, atau masalah tidak nyambung dengan solusi.

#### K2. Solusi & cara kerja
- **Sangat baik**: alur kerja dijelaskan dari input → proses → output; komponen atau teknologi utama disebut dan perannya jelas (diagram, arsitektur, atau penjelasan lisan yang runtut).
- **Cukup**: daftar fitur tanpa penjelasan bagaimana sistem bekerja.
- **Sangat kurang**: hanya nama produk dan slogan.

#### K3. Demo purwarupa (indikator terpenting)
Video wajib menunjukkan demo atau cara kerja purwarupa.
- **Sangat baik**: purwarupa nyata dioperasikan di layar (screen recording aplikasi yang berjalan, atau alat fisik yang bekerja), memperlihatkan alur inti dari awal sampai hasil, dan hasilnya masuk akal.
- **Baik**: demo nyata tetapi hanya sebagian alur, atau potongannya terlalu cepat untuk diikuti.
- **Cukup**: hanya mock-up statis/Figma/slide screenshot, atau demo yang tidak jelas apakah benar berjalan.
- **Kurang/Sangat kurang**: tidak ada demo, atau "demo" hanya animasi konsep.
- Tanda bahaya yang menurunkan skor: data dummy yang tidak konsisten, angka di layar yang salah hitung, klaim fitur yang tidak pernah ditunjukkan.

#### K4. Keunggulan & nilai inovasi
- **Sangat baik**: pembeda dari solusi yang sudah ada disebut secara eksplisit (pesaing atau cara lama dibandingkan), dan klaim keunggulan dibuktikan atau setidaknya dapat diuji.
- **Cukup**: keunggulan berupa kata sifat ("lebih efisien, murah, canggih") tanpa pembanding.
- **Sangat kurang**: tidak disebut.

#### K5. Akurasi & konsistensi klaim
- Cek angka, satuan, dan istilah teknis yang diucapkan atau tampil di layar. Cek juga konsistensinya dengan pitch deck bila deck tersedia.
- **Sangat baik**: tidak ada kesalahan; klaim diberi batasan yang jujur.
- **Kurang**: ada salah hitung, istilah teknis keliru, atau klaim besar tanpa dasar ("akurasi 99%", "dampak nasional").
- Klaim yang tidak bisa diverifikasi dari video **bukan** kesalahan. Catat sebagai "perlu verifikasi" saja, dan jangan menurunkan skor hanya karena ragu.

---

### B. Desain Visual (30%)

Pertanyaan inti: *apakah visual membantu juri memahami isi, atau malah menghalangi?*
Visual yang bagus tidak boleh menutupi isi yang kosong. Nilai aspek ini secara terpisah, dan jangan biarkan nilainya mengangkat aspek Konten (halo effect).

#### V1. Kualitas teknis gambar
- Resolusi (≥720p sesuai ketentuan), fokus, kestabilan kamera, pencahayaan, dan ada tidaknya artefak kompresi.
- Video vertikal di layar horizontal, gambar goyang, atau wajah gelap menurunkan skor.
- Pakai metadata (resolusi, orientasi) dan contact sheet sebagai bukti.

#### V2. Keterbacaan teks & grafis di layar
- Ukuran font cukup besar, kontras baik, teks tampil cukup lama untuk dibaca, dan screen recording demo masih terbaca (tidak terlalu kecil atau kabur).
- **Kurang**: slide padat teks ditampilkan sebentar; tulisan UI aplikasi tidak terbaca.

#### V3. Komposisi & konsistensi gaya
- Tata letak rapi, gaya (warna, tipografi, logo) konsisten, transisi tidak berlebihan, dan identitas tim/produk jelas (judul, nama tim, tema).

#### V4. Kesesuaian visual dengan isi
- Visual menunjukkan apa yang sedang dibicarakan (saat menjelaskan sensor, sensornya terlihat; saat menjelaskan fitur, layarnya tampil).
- **Kurang**: talking head atau stok footage terus-menerus padahal yang dijelaskan adalah produk.
- Data `visual_change.json` (porsi frame yang berubah, tampilan statis terpanjang) membantu: tampilan statis >60 detik pada slide atau wajah biasanya menandakan visual pasif.

---

### C. Penyampaian (30%)

Pertanyaan inti: *apakah pesan sampai dengan jelas, runtut, dan meyakinkan dalam waktu yang tersedia?*

#### P1. Struktur & alur cerita
- Urutan logis: pembuka (tim/produk) → masalah → solusi → demo → keunggulan → penutup/ajakan.
- Transisi antarbagian jelas; tidak meloncat-loncat atau mengulang.
- Bukti: urutan topik dalam transkrip beserta cap waktunya.

#### P2. Kejelasan bahasa & artikulasi
- Kalimat utuh, istilah teknis dijelaskan, tidak membaca naskah secara monoton (terlihat dari kalimat panjang kaku tanpa jeda), dan jarang memakai kata pengisi.
- Proksi dari data: `filler_per_100_words` (>3 mulai mengganggu), `unclear_ratio` (>0,2 berarti banyak bagian sulit ditangkap mesin, biasanya karena artikulasi atau audio).

#### P3. Kualitas audio
- Suara jelas, keras-pelan stabil, tanpa noise, gema, atau clipping, dan musik latar tidak menutupi suara.
- Acuan: integrated loudness sekitar −14 s/d −18 LUFS cocok untuk web; < −26 LUFS terlalu pelan; true peak > −0,5 dBFS berisiko pecah.
- Musik berhak cipta tanpa izin adalah pelanggaran ketentuan. Claude tidak bisa mengenali lagu dari audio, jadi tandai "perlu dicek juri" bila ada indikasi musik (mis. frame menampilkan judul lagu, atau transkrip berisi lirik).

#### P4. Tempo & manajemen waktu
- Tempo bicara wajar: ±110–160 kata per menit saat berbicara. >180 terlalu cepat untuk diikuti, <90 terkesan lambat atau terlalu banyak jeda.
- Porsi waktu seimbang: demo tidak terjepit di 20 detik terakhir, dan intro tidak memakan >25% durasi.
- Durasi sesuai ketentuan (lihat cek kepatuhan; pelanggaran durasi dicatat di kepatuhan, lalu tercermin di sini hanya bila memengaruhi penyampaian).

#### P5. Daya yakin & kehadiran tim
- Antusiasme dan keyakinan terdengar dari pilihan kata dan terlihat dari frame (presenter tampil, ekspresi), anggota tim diperkenalkan dengan peran, dan penutup kuat (ringkasan nilai + ajakan).
- Indikator ini paling subjektif. Beri skor dengan hati-hati dan sebutkan buktinya.

---

### Saat data tidak lengkap

| Data hilang | Dampak | Yang dilakukan |
|---|---|---|
| Transkrip | P1, P2, P4 tidak bisa dinilai andal; K1–K5 hanya dari teks di layar | Beri skor P1/P2/P4 **hanya** jika frame cukup bukti, tandai "parsial", dan tulis rentang keyakinan. Jangan mengarang isi ucapan. |
| Audio sama sekali | P3 = 0 sampai 39 (video tanpa suara melanggar ketentuan kualitas) | Catat di kepatuhan. |
| Pitch deck | K5 hanya mengecek konsistensi internal video | Tulis "konsistensi dengan deck belum dicek". |
| Video tidak bisa diakses/rusak | Tidak dinilai | Laporkan; menurut guidebook, ini memengaruhi aspek Presentation. |

---

## Lampiran B: Template lembar nilai

```markdown
# Lembar Nilai Video: {Nama Tim} — {Judul Karya}

| | |
|---|---|
| File | {nama file} |
| Kategori / Tema | {SMA/SMK atau Mahasiswa} / {tema} |
| Durasi · Resolusi | {mm:ss} · {WxH, orientasi} |
| Sumber bukti | contact sheet ({n} frame, tiap {x} s) · transkrip {otomatis/subtitle/tidak ada} · statistik audio · deck {ada/tidak} |
| Keyakinan penilaian | {Tinggi / Sedang / Rendah}: {alasan singkat, mis. "tanpa transkrip, Penyampaian parsial"} |

## Kepatuhan teknis
- [OK/TIDAK SESUAI] Durasi …
- [OK/TIDAK SESUAI] Resolusi …
- [OK/TIDAK SESUAI] Format …
- [OK/TIDAK SESUAI] Nama file …
- [OK/PERLU DICEK] Isi wajib: masalah–solusi / demo purwarupa / keunggulan
- [PERLU DICEK] Musik berhak cipta …

## Skor

| Aspek | Sub-indikator | Skor | Bukti (cap waktu) |
|---|---|---|---|
| Konten (40%) | K1 Masalah & konteks | | |
| | K2 Solusi & cara kerja | | |
| | K3 Demo purwarupa | | |
| | K4 Keunggulan & nilai inovasi | | |
| | K5 Akurasi & konsistensi klaim | | |
| | **Rata-rata Konten** | **K** | |
| Visual (30%) | V1 Kualitas teknis gambar | | |
| | V2 Keterbacaan teks & grafis | | |
| | V3 Komposisi & konsistensi gaya | | |
| | V4 Kesesuaian visual dengan isi | | |
| | **Rata-rata Visual** | **V** | |
| Penyampaian (30%) | P1 Struktur & alur | | |
| | P2 Kejelasan bahasa & artikulasi | | |
| | P3 Kualitas audio | | |
| | P4 Tempo & manajemen waktu | | |
| | P5 Daya yakin & kehadiran tim | | |
| | **Rata-rata Penyampaian** | **P** | |
| | **Nilai Video = 0,4K + 0,3V + 0,3P** | **{nilai}** | |

## Umpan balik empat lensa

**Juri: putusan.** Satu-dua kalimat: alasan nilai ini, dan faktor yang paling menentukan.

**Reviewer: klaim vs bukti.**
- Klaim "…" ({mm:ss}) → {terbukti di layar / tidak ditunjukkan / bertentangan dengan …}

**Inventor: kelayakan teknis.** Apakah yang didemokan benar-benar bekerja seperti diklaim? Apa titik lemah teknis yang terlihat?

**Inkubator: kesiapan pasar.** Pengguna, adopsi, model keberlanjutan, dan langkah validasi berikutnya yang paling murah.

## 3 perbaikan prioritas untuk video berikutnya
1. …
2. …
3. …
```