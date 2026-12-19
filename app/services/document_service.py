import os

ALLOWED_DOCUMENT_EXTENSIONS = {".pdf", ".doc", ".docx", ".txt", ".md"}
BLOCKED_IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".bmp",
    ".heic",
    ".heif",
}


def _sanitize_utf8(text: str) -> str:
    if not text:
        return ""
    return text.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore")


def extract_text_from_file(
    file_path: str,
    file_extension: str,
    max_chars: int = 6000,
) -> str:
    """
    Mengekstrak teks dari dokumen PDF, DOCX/DOC, atau TXT/MD saja.
    File gambar ditolak agar tidak memicu asumsi/halusinasi pada LLM teks.
    """
    ext = (file_extension or "").lower()
    if ext in BLOCKED_IMAGE_EXTENSIONS:
        raise ValueError(
            "Pengunggahan foto/gambar tidak didukung. "
            "Gunakan dokumen PDF/Word atau tautan GitHub."
        )
    if ext not in ALLOWED_DOCUMENT_EXTENSIONS:
        raise ValueError(f"Format berkas tidak didukung: {ext or 'tidak diketahui'}")

    chunks: list[str] = []
    total_chars = 0

    try:
        if ext == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(file_path)
            for idx, page in enumerate(reader.pages):
                text = _sanitize_utf8(page.extract_text() or "").strip()
                if not text:
                    continue
                header = f"[Halaman {idx + 1}]\n"
                remaining = max_chars - total_chars
                if remaining <= 0:
                    break
                piece = (header + text)[:remaining]
                chunks.append(piece)
                total_chars += len(piece)

        elif ext == ".docx":
            from docx import Document

            doc = Document(file_path)
            for paragraph in doc.paragraphs:
                text = _sanitize_utf8(paragraph.text or "").strip()
                if not text:
                    continue
                remaining = max_chars - total_chars
                if remaining <= 0:
                    break
                piece = text[:remaining]
                chunks.append(piece)
                total_chars += len(piece)

            for table in doc.tables:
                if total_chars >= max_chars:
                    break
                for row in table.rows:
                    row_text = " | ".join(
                        _sanitize_utf8(cell.text or "").strip() for cell in row.cells
                    ).strip(" |")
                    if not row_text:
                        continue
                    remaining = max_chars - total_chars
                    if remaining <= 0:
                        break
                    piece = row_text[:remaining]
                    chunks.append(piece)
                    total_chars += len(piece)

        elif ext == ".doc":
            with open(file_path, "rb") as f:
                raw_bytes = f.read()
            decoded = _sanitize_utf8(raw_bytes.decode("latin-1", errors="ignore"))
            printable = "".join(
                ch if ch.isprintable() or ch in "\n\t " else " " for ch in decoded
            )
            chunks.append(printable[:max_chars])

        elif ext in [".txt", ".md"]:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = _sanitize_utf8(f.read())
            chunks.append(content[:max_chars])

    except Exception as e:
        print(f"[DOCUMENT PARSE ERROR] Gagal mengekstrak {file_path}: {e}")
        raise

    return _sanitize_utf8("\n".join(chunks)).strip()
