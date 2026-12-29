"""B2B PDF catalog generator. Uses the existing local Doran font; raises if no font can be loaded."""
from __future__ import annotations

import io
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
FONT_CANDIDATES = [
    PROJECT_ROOT / "public" / "assets" / "fonts" / "DoranFaNum-VF.ttf",
    PROJECT_ROOT / "public" / "assets" / "fonts" / "DoranNoEn-VF.ttf",
    PROJECT_ROOT / "public" / "assets" / "fonts" / "YekanBakhFaNum-VF.ttf",
]


class PdfFontError(RuntimeError):
    pass


def _fa(text: str) -> str:
    import arabic_reshaper
    from bidi.algorithm import get_display

    return get_display(arabic_reshaper.reshape(str(text)))


def build_catalog_pdf(products: list[dict], title: str = "کاتالوگ همکاری طلای عقیق یزد") -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    font_name = None
    for path in FONT_CANDIDATES:
        if not path.exists():
            continue
        try:
            pdfmetrics.registerFont(TTFont(f"AghighFont_{path.stem.replace('-', '_')}", str(path)))
            font_name = f"AghighFont_{path.stem.replace('-', '_')}"
            break
        except Exception:  # noqa: BLE001
            continue
    if not font_name:
        raise PdfFontError("No embeddable Persian font could be loaded from public/assets/fonts.")

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    c.setFont(font_name, 16)
    c.drawRightString(width - 48, height - 64, _fa(title))
    c.setFont(font_name, 9)
    c.drawRightString(width - 48, height - 84, _fa("قیمت همکاری: استعلام از طریق پرتال همکاران — بدون درج قیمت خودکار"))
    y = height - 120
    for p in products:
        if y < 70:
            c.showPage()
            c.setFont(font_name, 12)
            y = height - 64
        name = _fa(p.get("name") or "")
        c.setFont(font_name, 11)
        c.drawRightString(width - 48, y, name)
        c.setFont(font_name, 9)
        meta = f"کد: {p.get('code') or '—'}   |   وزن: {p.get('weightG')} گرم   |   مجموعه: {p.get('collection') or '—'}"
        c.drawRightString(width - 48, y - 15, _fa(meta))
        y -= 42
    c.save()
    return buf.getvalue()
