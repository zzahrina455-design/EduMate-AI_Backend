import os
from groq import Groq

_client = None

# Model prioritas utama untuk Chat / RAG (hindari model vision di daftar teks)
PRIORITY_MODELS = [
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
]


def _sanitize_utf8(text: str) -> str:
    if not text:
        return ""
    return text.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore")


def get_groq_client() -> Groq:
    global _client
    if _client is None:
        api_key = os.getenv("GROQ_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GROQ_API_KEY belum diatur di Environment Variables")
        _client = Groq(api_key=api_key)
    return _client


def get_filtered_groq_models() -> list[str]:
    """
    Mengambil model aktif dari Groq dan memfilter hanya model chat/RAG yang valid.
    """
    try:
        client = get_groq_client()
        models_page = client.models.list()
        all_active = [m.id for m in models_page.data if getattr(m, "active", True)]

        ignored_keywords = [
            "safeguard",
            "guard",
            "whisper",
            "orpheus",
            "allam",
            "audio",
            "vision",
            "embed",
            "prompt-guard",
        ]

        valid_models: list[str] = []
        for pm in PRIORITY_MODELS:
            if pm in all_active and pm not in valid_models:
                valid_models.append(pm)

        for model_id in all_active:
            lower_id = model_id.lower()
            if model_id not in valid_models and not any(
                kw in lower_id for kw in ignored_keywords
            ):
                valid_models.append(model_id)

        if valid_models:
            return valid_models
    except Exception as e:
        print(f"[GROQ MODEL FETCH WARNING] Gagal mengambil list model: {e}")

    return PRIORITY_MODELS


def call_openrouter(
    prompt: str,
    system_prompt: str = "",
    json_mode: bool = True,
) -> str:
    """
    Eksekusi LLM Groq dengan pemfilteran model RAG dan opsi JSON mode.
    """
    clean_prompt = _sanitize_utf8(prompt)
    clean_system = _sanitize_utf8(system_prompt)

    try:
        client = get_groq_client()
    except Exception as e:
        raise RuntimeError(f"Error LLM Service (Groq): {e}") from e

    models_to_try = get_filtered_groq_models()
    last_error = ""

    for model_name in models_to_try:
        try:
            kwargs = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": clean_system},
                    {"role": "user", "content": clean_prompt},
                ],
                "temperature": 0.3 if json_mode else 0.5,
                "max_completion_tokens": 2048,
                "top_p": 1,
                "stream": False,
            }
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}

            completion = client.chat.completions.create(**kwargs)
            content = _sanitize_utf8(completion.choices[0].message.content or "")
            print(f"[GROQ LLM SUCCESS] Berhasil menggunakan model aktif: {model_name}")
            return content

        except Exception as e:
            last_error = str(e)
            print(
                f"[GROQ LLM NOTICE] Model '{model_name}' gagal ({e}). Mencoba model berikutnya..."
            )

    raise RuntimeError(f"Error LLM Service (Groq): {last_error}")
