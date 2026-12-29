"""Upload validation: allowlist, magic bytes, size limit, filename sanitization, active content blocking."""
from __future__ import annotations

import io
import re
import unicodedata

MAX_UPLOAD_BYTES = 5 * 1024 * 1024

# extension -> allowed MIME types
ALLOWED: dict[str, set[str]] = {
    "jpg": {"image/jpeg"},
    "jpeg": {"image/jpeg"},
    "png": {"image/png"},
    "webp": {"image/webp"},
    "gif": {"image/gif"},
    "bmp": {"image/bmp"},
    "pdf": {"application/pdf"},
    "doc": {"application/msword"},
    "docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
}

ALLOWED_IMAGES = {"image/jpeg", "image/png", "image/webp"}


def sanitize_filename(name: str) -> str:
    raw = unicodedata.normalize("NFKC", str(name or "file"))
    raw = raw.replace("\\", "/").split("/")[-1]
    raw = re.sub(r"\.\.+", ".", raw)
    raw = re.sub(r"[^A-Za-z0-9._-]", "_", raw).strip("._")
    if not raw:
        raw = "file"
    return raw[:120]


def _magic_ok(ext: str, data: bytes) -> bool:
    if ext in ("jpg", "jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if ext == "png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == "webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if ext == "gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if ext == "bmp":
        return data.startswith(b"BM")
    if ext == "pdf":
        return data.startswith(b"%PDF-")
    if ext == "doc":
        return data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
    if ext == "docx":
        return data.startswith(b"PK\x03\x04")
    return False


def validate_upload(filename: str, content_type: str | None, data: bytes, *, max_bytes: int = MAX_UPLOAD_BYTES, allowed=None) -> dict:
    """Return {ok, code?, filename?, ext?, mime?, size?}. Never stores data."""
    if not filename or "\x00" in filename:
        return {"ok": False, "code": "INVALID_FILENAME", "message": "نام فایل نامعتبر است."}
    if ".." in filename.replace("\\", "/").split("/") or filename.startswith(("/", "\\")) or ":" in filename:
        return {"ok": False, "code": "PATH_TRAVERSAL_BLOCKED", "message": "مسیر فایل نامعتبر است."}
    clean = sanitize_filename(filename)
    if "." not in clean:
        return {"ok": False, "code": "MISSING_EXTENSION", "message": "پسوند فایل مشخص نیست."}
    ext = clean.rsplit(".", 1)[1].lower()
    allow = set(allowed) if allowed else set(ALLOWED)
    if ext not in allow:
        return {"ok": False, "code": "EXTENSION_NOT_ALLOWED", "message": "این نوع فایل مجاز نیست."}
    if ext == "docx" or ext == "doc" or ext == "pdf" or ext in ("jpg", "jpeg", "png", "webp", "gif", "bmp"):
        pass
    if not data:
        return {"ok": False, "code": "EMPTY_FILE", "message": "فایل خالی است."}
    if len(data) > max_bytes:
        return {"ok": False, "code": "FILE_TOO_LARGE", "message": "حجم فایل بیش از حد مجاز است."}
    mime = (content_type or "").split(";")[0].strip().lower()
    if mime not in ALLOWED[ext]:
        return {"ok": False, "code": "MIME_EXTENSION_MISMATCH", "message": "نوع اعلام‌شده با پسوند فایل هم‌خوانی ندارد."}
    if not _magic_ok(ext, data):
        return {"ok": False, "code": "MAGIC_BYTES_MISMATCH", "message": "محتوای واقعی فایل با نوع اعلام‌شده هم‌خوانی ندارد."}
    if ext == "pdf":
        if b"/JavaScript" in data or b"/JS" in data or b"/Launch" in data or b"/OpenAction" in data:
            return {"ok": False, "code": "ACTIVE_CONTENT_BLOCKED", "message": "محتوای فعال در PDF مجاز نیست."}
    return {"ok": True, "filename": clean, "ext": ext, "mime": mime, "size": len(data)}


def validate_image_for_vto(filename: str, content_type: str | None, data: bytes, *, max_bytes: int = MAX_UPLOAD_BYTES) -> dict:
    result = validate_upload(filename, content_type, data, max_bytes=max_bytes, allowed={"jpg", "jpeg", "png", "webp"})
    if not result["ok"]:
        return result
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            img.verify()
            fmt = (img.format or "").lower()
            width, height = img.size
    except Exception:  # noqa: BLE001
        return {"ok": False, "code": "UNREADABLE_IMAGE", "message": "تصویر قابل خواندن نیست."}
    expected = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "webp": "webp"}[result["ext"]]
    if fmt != expected:
        return {"ok": False, "code": "IMAGE_FORMAT_MISMATCH", "message": "قالب تصویر با پسوند هم‌خوانی ندارد."}
    if width * height > 40_000_000:
        return {"ok": False, "code": "IMAGE_TOO_LARGE_DIMENSIONS", "message": "ابعاد تصویر بیش از حد مجاز است."}
    result.update({"width": width, "height": height})
    return result


def pdf_has_active_content(data: bytes) -> bool:
    return any(marker in data for marker in (b"/JavaScript", b"/JS", b"/Launch"))
