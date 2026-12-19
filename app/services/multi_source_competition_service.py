import os
from datetime import datetime, timezone
import httpx

from app.services.apify_service import (
    calculate_match_probability,
    clean_text,
    parse_date_text,
)

TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")
SERPER_API_KEY = os.getenv("SERPER_API_KEY")


def _normalize_candidate(
    title: str,
    description: str,
    url: str,
    source_label: str,
    raw_date_hint: str = "",
) -> dict | None:
    caption = clean_text(f"{title}\n{description}\n{raw_date_hint}").strip()
    if not url or not caption:
        return None

    probability = calculate_match_probability(caption)
    if probability <= 50:
        return None

    deadline = parse_date_text(f"{raw_date_hint}\n{description}\n{title}")
    if deadline is None:
        return None

    return {
        "title": clean_text(title)[:100] or f"Kompetisi ({source_label})",
        "description": clean_text(description)[:1000],
        "requirements": (
            f"Sumber: {source_label}. Estimasi Peluang Relevansi: {probability}%. "
            "Cek detail persyaratan lengkap pada tautan sumber."
        ),
        "deadline": deadline.replace(tzinfo=None),
        "social_media_link": url,
    }


def fetch_tavily_competitions() -> list[dict]:
    if not TAVILY_API_KEY:
        return []

    queries = [
        "lomba mahasiswa nasional pendaftaran deadline 2027",
        "business plan competition essay lomba pelajar deadline",
        "hackathon gemastik kompetisi IT pendaftaran",
    ]
    candidates: list[dict] = []

    try:
        with httpx.Client(timeout=20.0) as client:
            for q in queries:
                resp = client.post(
                    "https://api.tavily.com/search",
                    json={
                        "api_key": TAVILY_API_KEY,
                        "query": q,
                        "max_results": 8,
                        "search_depth": "basic",
                    },
                )
                if resp.status_code != 200:
                    continue
                for row in resp.json().get("results", []):
                    cand = _normalize_candidate(
                        title=row.get("title", ""),
                        description=row.get("content", ""),
                        url=row.get("url", ""),
                        source_label="Tavily",
                    )
                    if cand:
                        candidates.append(cand)
    except Exception as err:
        print(f"[TAVILY WARNING] {err}")

    return candidates


def fetch_serper_competitions() -> list[dict]:
    if not SERPER_API_KEY:
        return []

    queries = [
        "lomba mahasiswa 2027 deadline pendaftaran",
        "kompetisi karya tulis ilmiah poster bisnis deadline",
    ]
    candidates: list[dict] = []

    try:
        with httpx.Client(timeout=20.0) as client:
            for q in queries:
                resp = client.post(
                    "https://google.serper.dev/search",
                    headers={
                        "X-API-KEY": SERPER_API_KEY,
                        "Content-Type": "application/json",
                    },
                    json={"q": q, "gl": "id", "hl": "id", "num": 10},
                )
                if resp.status_code != 200:
                    continue
                for row in resp.json().get("organic", []):
                    cand = _normalize_candidate(
                        title=row.get("title", ""),
                        description=row.get("snippet", ""),
                        url=row.get("link", ""),
                        source_label="Serper",
                        raw_date_hint=row.get("date", ""),
                    )
                    if cand:
                        candidates.append(cand)
    except Exception as err:
        print(f"[SERPER WARNING] {err}")

    return candidates


def collect_extra_competition_candidates() -> list[dict]:
    all_items: list[dict] = []
    all_items.extend(fetch_tavily_competitions())
    all_items.extend(fetch_serper_competitions())

    deduped: dict[str, dict] = {}
    for item in all_items:
        deduped[item["social_media_link"]] = item
    return list(deduped.values())
