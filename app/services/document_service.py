import os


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
    Mengekstrak teks dari file PDF, DOCX/DOC, TXT/MD, atau Gambar secara aman.
    """
    ext = (file_extension or "").lower()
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

            # Ambil juga isi tabel di DOCX jika ada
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
            # Fallback ekstraksi teks mentah untuk .doc lama (bukan XML .docx)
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

        elif ext in [".jpg", ".jpeg", ".png"]:
            filename = os.path.basename(file_path)
            info = f"[Gambar Diunggah: {filename}]"
            try:
                from PIL import Image

                with Image.open(file_path) as img:
                    img.verify()
                with Image.open(file_path) as img:
                    w, h = img.size
                    info = f"[Gambar Diunggah: {filename} | Format: {img.format} | Ukuran: {w}x{h}px]"
            except Exception:
                pass
            chunks.append(info)

    except Exception as e:
        print(f"[DOCUMENT PARSE ERROR] Gagal mengekstrak {file_path}: {e}")

    return _sanitize_utf8("\n".join(chunks)).strip()
