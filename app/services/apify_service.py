import os
import re
from io import BytesIO
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen
from apify_client import ApifyClient
from sqlalchemy.orm import Session
from app.models.models import Competition

APIFY_API_KEY = os.getenv("APIFY_API_KEY")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_VISION_MODEL = os.getenv(
    "OPENROUTER_VISION_MODEL", "google/gemini-2.0-flash-001"
)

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
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "okt": 10,
    "oktober": 10,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "nop": 11,
    "november": 11,
    "des": 12,
    "desember": 12,
    "dec": 12,
    "december": 12,
}


def clean_text(text: str) -> str:
    """Membersihkan teks dari byte UTF-8 yang rusak/tidak valid."""
    if not text:
        return ""
    return text.encode("utf-8", "ignore").decode("utf-8")


def parse_date_text(text: str) -> datetime | None:
    """Mengekstrak tanggal deadline dari teks (caption atau hasil OCR poster)."""
    if not text:
        return None

    lowered = text.lower()
    context_match = re.search(
        r"(deadline|batas\s*(?:akhir|pendaftaran|kumpul|submit)|registrasi|pendaftaran|close|closing|sampai\s*tanggal|tgl\s*akhir|timeline|akhir\s*pengumpulan)[^\n]{0,100}",
        lowered,
    )
    search_scope = context_match.group(0) if context_match else lowered

    # Pola 1: DD Bulan YYYY
    month_names = "|".join(sorted(MONTH_MAP.keys(), key=len, reverse=True))
    m_named = re.search(
        rf"\b(\d{{1,2}})\s+({month_names})\s+(\d{{4}})\b",
        search_scope,
    )
    if m_named:
        day = int(m_named.group(1))
        month = MONTH_MAP[m_named.group(2)]
        year = int(m_named.group(3))
        try:
            return datetime(year, month, day, 23, 59, 59, tzinfo=timezone.utc)
        except ValueError:
            return None

    # Pola 2: DD/MM/YYYY atau DD-MM-YYYY
    m_numeric = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", search_scope)
    if m_numeric:
        day = int(m_numeric.group(1))
        month = int(m_numeric.group(2))
        year = int(m_numeric.group(3))
        try:
            return datetime(year, month, day, 23, 59, 59, tzinfo=timezone.utc)
        except ValueError:
            return None

    return None


def extract_deadline_from_caption(caption: str, now: datetime) -> datetime | None:
    """Mengekstrak tanggal deadline asli dari caption (tidak mengarang)."""
    parsed = parse_date_text(caption)
    if parsed is None:
        return None
    return parsed


def extract_image_urls(item: dict) -> list[str]:
    """Mengambil daftar URL gambar dari item dataset Apify Instagram."""
    urls: list[str] = []

    display_url = item.get("displayUrl")
    if isinstance(display_url, str) and display_url.startswith("http"):
        urls.append(display_url)

    for key in ("images", "sidecarImages"):
        val = item.get(key)
        if isinstance(val, list):
            for u in val:
                if isinstance(u, str) and u.startswith("http") and u not in urls:
                    urls.append(u)

    return urls[:3]  # Batasi maksimal 3 gambar per post agar hemat kuota/waktu


def _ocr_with_openrouter(image_url: str) -> str:
    """Baca teks deadline dari gambar poster via OpenRouter Vision."""
    if not OPENROUTER_API_KEY:
        return ""
    try:
        import httpx

        payload = {
            "model": OPENROUTER_VISION_MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "Baca poster lomba ini. Tuliskan HANYA tanggal deadline/batas akhir "
                                "pendaftaran atau pengumpulan yang tertulis di gambar (format DD Bulan YYYY "
                                "atau DD/MM/YYYY). Jika tidak ada tanggal deadline, jawab TIDAK_ADA."
                            ),
                        },
                        {"type": "image_url", "image_url": {"url": image_url}},
                    ],
                }
            ],
            "max_tokens": 80,
        }
        headers = {
            "Authorization": f"Bearer {OPENROUTER_API_KEY}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers=headers,
                json=payload,
            )
            if resp.status_code == 200:
                data = resp.json()
                content = (
                    data.get("choices", [{}])[0].get("message", {}).get("content", "")
                )
                return "" if "TIDAK_ADA" in content.upper() else clean_text(content)
    except Exception as err:
        print(f"[OCR OPENROUTER WARNING] {err}")
    return ""


def _ocr_with_tesseract(image_url: str) -> str:
    """Fallback OCR lokal menggunakan Pillow + pytesseract jika tersedia."""
    try:
        from PIL import Image
        import pytesseract

        req = Request(image_url, headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=15) as response:
            img_bytes = response.read()
        img = Image.open(BytesIO(img_bytes))
        text = pytesseract.image_to_string(img, lang="ind+eng")
        return clean_text(text)
    except Exception as err:
        print(f"[OCR TESSERACT WARNING] {err}")
    return ""


def extract_deadline_from_image_urls(
    image_urls: list[str], now: datetime
) -> datetime | None:
    """Fallback membaca deadline dari gambar postingan jika caption tidak memuat tanggal."""
    for url in image_urls:
        ocr_text = _ocr_with_openrouter(url) or _ocr_with_tesseract(url)
        if not ocr_text:
            continue
        parsed = parse_date_text(ocr_text)
        if parsed is not None:
            return parsed
    return None


def calculate_match_probability(caption: str) -> int:
    """Menghitung persentase peluang relevansi/kecocokan berdasarkan bobot kata kunci."""
    text = caption.lower()

    excluded_keywords = [
        "webinar",
        "kelas online",
        "kelas gratis",
        "workshop",
        "seminar",
        "talkshow",
        "sosialisasi",
        "pelatihan",
        "bootcamp",
        "kursus",
        "bimbingan belajar",
        "sharing session",
        "podcast",
        "duta kampus",
        "duta inspirasi",
        "pemilihan duta",
        "lomba baca puisi",
        "lomba menyanyi",
    ]
    if any(ex in text for ex in excluded_keywords):
        return 0

    primary_tech = [
        "iot",
        "ai",
        "artificial intelligence",
        "machine learning",
        "deep learning",
        "hackathon",
        "gemastik",
        "robotik",
        "smart agriculture",
        "smart farming",
        "smart city",
        "sensor",
        "esp32",
        "arduino",
        "microcontroller",
    ]

    secondary_tech = [
        "it",
        "ui/ux",
        "web development",
        "app development",
        "software",
        "hardware",
        "programming",
        "code",
        "coding",
        "data science",
        "cyber security",
        "cloud",
        "automation",
        "sistem informasi",
        "teknik informatika",
        "informatika",
        "digital",
        "startup",
    ]

    event_keywords = [
        "lomba",
        "competition",
        "kompetisi",
        "challenge",
        "championship",
        "call for proposal",
        "pendanaan",
        "hibah",
        "grant",
        "funding",
        "inkubasi",
        "pkm",
    ]

    if not any(kw in text for kw in event_keywords):
        return 20

    score = 40
    primary_matches = sum(1 for kw in primary_tech if kw in text)
    if primary_matches > 0:
        score += min(primary_matches * 25, 45)

    secondary_matches = sum(1 for kw in secondary_tech if kw in text)
    if secondary_matches > 0:
        score += min(secondary_matches * 15, 30)

    return min(score, 98)


async def fetch_and_store_instagram_competitions(
    db: Session, force_refresh: bool = False
):
    if not APIFY_API_KEY:
        print("[APIFY ERROR] APIFY_API_KEY belum disetel di file .env!")
        return {"error": "API Key Apify belum dikonfigurasi"}

    client = ApifyClient(APIFY_API_KEY)

    target_urls = [
        # Akun agregator lomba lintas bidang
        "https://www.instagram.com/infokompetisi/",
        "https://www.instagram.com/lombamahasiswa.id/",
        "https://www.instagram.com/infolomba/",
        "https://www.instagram.com/infolomba.id/",
        # Tagar umum & lintas bidang
        "https://www.instagram.com/explore/tags/infolomba/",
        "https://www.instagram.com/explore/tags/lombamahasiswa/",
        "https://www.instagram.com/explore/tags/lombasma/",
        "https://www.instagram.com/explore/tags/lombapelajar/",
        "https://www.instagram.com/explore/tags/lombabisnis/",
        "https://www.instagram.com/explore/tags/businessplancompetition/",
        "https://www.instagram.com/explore/tags/lombaesai/",
        "https://www.instagram.com/explore/tags/lombakarya/",
        "https://www.instagram.com/explore/tags/lombalkti/",
        "https://www.instagram.com/explore/tags/lombaposter/",
        "https://www.instagram.com/explore/tags/lombadesain/",
        "https://www.instagram.com/explore/tags/lombafotografi/",
        "https://www.instagram.com/explore/tags/lombavideo/",
        "https://www.instagram.com/explore/tags/lombadebat/",
        "https://www.instagram.com/explore/tags/lombapkm/",
        "https://www.instagram.com/explore/tags/pendanaanmahasiswa/",
        # Tagar TI & teknologi
        "https://www.instagram.com/explore/tags/gemastik/",
        "https://www.instagram.com/explore/tags/lombait/",
        "https://www.instagram.com/explore/tags/hackathonindonesia/",
        "https://www.instagram.com/explore/tags/iotindonesia/",
        "https://www.instagram.com/explore/tags/lombauiux/",
    ]

    now = datetime.now(timezone.utc)
    max_deadline = now + timedelta(days=90)

    try:
        run = client.actor("apify/instagram-scraper").call(
            run_input={
                "directUrls": target_urls,
                "resultsLimit": 150,
            }
        )

        dataset_id = (
            getattr(run, "default_dataset_id", None)
            or getattr(run, "defaultDatasetId", None)
            or (
                run.get("default_dataset_id") or run.get("defaultDatasetId")
                if isinstance(run, dict)
                else None
            )
        )

        if not dataset_id:
            raise ValueError(
                "Gagal mendapatkan default_dataset_id dari hasil eksekusi."
            )

        dataset_items = list(client.dataset(dataset_id).iterate_items())

        valid_candidates: list[dict] = []
        skipped_count = 0

        for item in dataset_items:
            raw_caption = item.get("caption", "")
            caption = clean_text(raw_caption)
            post_url = item.get("url", "")

            if not post_url or not caption:
                continue

            probability = calculate_match_probability(caption)
            if probability <= 50:
                skipped_count += 1
                continue

            # 1. Coba ambil deadline dari caption dulu
            deadline = extract_deadline_from_caption(caption, now)

            # 2. Jika tidak ada di caption, fallback ke gambar postingan (OCR)
            if deadline is None:
                image_urls = extract_image_urls(item)
                deadline = extract_deadline_from_image_urls(image_urls, now)

            if deadline is None or not (now <= deadline <= max_deadline):
                skipped_count += 1
                continue

            title_lines = [line.strip() for line in caption.split("\n") if line.strip()]
            title = (
                clean_text(title_lines[0][:100])
                if title_lines
                else "Kompetisi IT & Inovasi Digital"
            )

            valid_candidates.append(
                {
                    "title": title,
                    "description": caption[:1000],
                    "requirements": (
                        f"Estimasi Peluang Relevansi: {probability}%. "
                        "Cek detail persyaratan lengkap pada tautan sumber."
                    ),
                    "deadline": deadline.replace(tzinfo=None),
                    "social_media_link": post_url,
                }
            )

        # Gabungkan kandidat dari Tavily & Serper sebelum disimpan ke DB
        from app.services.multi_source_competition_service import (
            collect_extra_competition_candidates,
        )

        extra_candidates = collect_extra_competition_candidates()
        seen_urls = {c["social_media_link"] for c in valid_candidates}
        for extra in extra_candidates:
            extra_dt = extra["deadline"].replace(tzinfo=timezone.utc)
            if extra["social_media_link"] not in seen_urls and (
                now <= extra_dt <= max_deadline
            ):
                valid_candidates.append(extra)
                seen_urls.add(extra["social_media_link"])

        new_count = 0
        updated_count = 0

        for cand in valid_candidates:
            try:
                existing = (
                    db.query(Competition)
                    .filter(Competition.social_media_link == cand["social_media_link"])
                    .first()
                )
                if existing:
                    existing.title = cand["title"]
                    existing.description = cand["description"]
                    existing.requirements = cand["requirements"]
                    existing.deadline = cand["deadline"]
                    db.commit()
                    updated_count += 1
                else:
                    new_comp = Competition(**cand)
                    db.add(new_comp)
                    db.commit()
                    new_count += 1
            except Exception as item_err:
                db.rollback()
                print(f"[APIFY WARNING] Gagal menyimpan item: {item_err}")
                continue

        # Hanya hapus lomba yang deadlinenya sudah lewat; lomba lama <= 90 hari tetap dipertahankan
        now_naive = now.replace(tzinfo=None)
        deleted_expired = (
            db.query(Competition)
            .filter(Competition.deadline < now_naive)
            .delete(synchronize_session=False)
        )
        db.commit()

        return {
            "message": (
                f"Sinkronisasi selesai: {new_count} baru, "
                f"{updated_count} diperbarui, {deleted_expired} kadaluwarsa dihapus, "
                f"{skipped_count} dilewati."
            ),
            "new_count": new_count,
            "updated_count": updated_count,
            "deleted_expired": deleted_expired,
            "skipped_count": skipped_count,
        }

    except Exception as e:
        db.rollback()
        print(f"[APIFY ERROR] Gagal melakukan scraping Instagram: {str(e)}")
        return {"error": str(e)}
