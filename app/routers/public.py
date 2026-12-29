"""Public tier + guest-safe catalog + compatibility endpoints + uploads validation + contact."""
from __future__ import annotations

import base64
import io
import secrets
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..deps import get_db, get_optional_user, get_settings, require_permission
from ..models import AnalyticsEvent, CatalogShare, ContactSubmission, User
from ..modules import module_descriptors
from ..pricing import FX_FIXTURES, PricingError, calculate_quote
from ..rbac import can_view_wholesale_price, role_permissions
from ..services import (
    add_audit, build_facets, find_product, is_collection_public, load_meshes, load_products, public_product,
)
from ..uploads import validate_upload

router = APIRouter(prefix="/api/v1", tags=["public"])
compat = APIRouter(tags=["compatibility"])

CANONICAL_ORIGIN = "https://aghighgold.webexir.net"
ALLOWED_ANALYTICS_EVENTS = {
    "page_view", "product_view", "filter_used", "load_more", "search", "contact_submit",
    "wholesale_register", "add_to_cart", "checkout_start", "purchase", "referral_tracked",
    "csat_submitted", "whatsapp_cta_click",
}
SORT_OPTIONS = [
    {"key": "newest", "label": "جدیدترین"},
    {"key": "bestseller", "label": "پرفروش‌ترین"},
]


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _visible_products() -> list[dict]:
    return [p for p in load_products() if is_collection_public(p.get("collection"))]


def _filter_products(products: list[dict], q, collection, category, color, size) -> list[dict]:
    out = products
    if collection:
        out = [p for p in out if p.get("collection") == collection]
    if q:
        needle = str(q).strip().lower()
        out = [p for p in out if needle in (str(p.get("name", "")) + " " + str(p.get("code", "")) + " " + str(p.get("slug", ""))).lower()]
    if category:
        out = [p for p in out if category in str(p.get("name", "")) or (category == "النگو" and "النگو" in str(p.get("name", "")))]
    if color:
        out = [p for p in out if color in public_product(p)["colors"]]
    if size:
        out = [p for p in out if size in public_product(p)["sizes"]]
    return out


def _whatsapp_links(settings, p: dict) -> dict:
    number = getattr(settings, "whatsapp_number", "989135504611")
    title = p.get("name") or ""
    code = p.get("code") or ""
    retail_text = f"سلام، درباره محصول «{title}» با کد {code} استعلام قیمت خرده‌فروشی دارم."
    wholesale_text = f"سلام، درباره محصول «{title}» با کد {code} استعلام قیمت همکاری (عمده) دارم."
    from urllib.parse import quote

    return {
        "number": number,
        "retail": f"https://wa.me/{number}?text={quote(retail_text)}",
        "wholesale": f"https://wa.me/{number}?text={quote(wholesale_text)}",
        "retailMessage": retail_text,
        "wholesaleMessage": wholesale_text,
        "includesTitleAndCode": bool(title and code),
    }


@router.get("/public/products")
def list_products(
    request: Request,
    q: str | None = None,
    collection: str | None = None,
    category: str | None = None,
    color: str | None = None,
    size: str | None = None,
    sort: str = "newest",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=6, ge=1, le=50),
    wholesale: bool = False,
    user: User | None = Depends(get_optional_user),
):
    if wholesale and not can_view_wholesale_price(user):
        raise HTTPException(status_code=401, detail={"code": "wholesale_auth_required", "price_visibility": "login_required", "message": "قیمت همکاری فقط برای حساب تأییدشده همکاری است."})
    if sort not in ("newest", "bestseller"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_SORT", "allowed": ["newest", "bestseller"], "message": "مرتب‌سازی فقط با گزینه‌های مجاز انجام می‌شود."})
    products = _visible_products()
    if collection and not is_collection_public(collection):
        raise HTTPException(status_code=404, detail={"code": "COLLECTION_NOT_FOUND", "message": "مجموعه پیدا نشد."})
    filtered = _filter_products(products, q, collection, category, color, size)
    total = len(filtered)
    start = (page - 1) * page_size
    page_items = filtered[start:start + page_size]
    items = []
    for p in page_items:
        item = public_product(p)
        if wholesale and can_view_wholesale_price(user):
            settings = get_settings(request)
            try:
                quote = calculate_quote(weight_g=p.get("weightG") or 0, rate_per_gram_irt=settings.gold_fixture["ratePerGramIRT"], rate_timestamp=settings.gold_fixture["rateTimestamp"])
                item["tradeQuote"] = quote
                item["priceVisibility"] = "wholesale_approved"
            except PricingError:
                pass
        items.append(item)
    return {
        "ok": True, "items": items, "total": total, "page": page, "pageSize": page_size,
        "priceVisibility": "wholesale_approved" if can_view_wholesale_price(user) else "login_required",
        "facets": build_facets(products), "sortOptions": SORT_OPTIONS, "sort": sort,
    }


@router.get("/public/products/{id_or_slug}")
def get_product(id_or_slug: str, user: User | None = Depends(get_optional_user)):
    p = find_product(id_or_slug)
    if not p or not is_collection_public(p.get("collection")):
        raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND", "message": "محصول پیدا نشد.", "boundary": "product_not_found"})
    return {"ok": True, "product": public_product(p), "priceVisibility": "login_required"}


@router.get("/public/collections")
def list_collections():
    products = _visible_products()
    collections: dict[str, dict] = {}
    for p in products:
        c = p.get("collection")
        if not c:
            continue
        collections.setdefault(c, {"slug": c, "count": 0, "name": c})
        collections[c]["count"] += 1
    return {"ok": True, "collections": list(collections.values()), "hiddenDraftCollectionsExcluded": True}


@router.get("/public/collections/{slug}")
def get_collection(slug: str, page: int = Query(default=1, ge=1), page_size: int = Query(default=12, ge=1, le=50)):
    if not is_collection_public(slug):
        raise HTTPException(status_code=404, detail={"code": "COLLECTION_NOT_FOUND", "message": "مجموعه پیدا نشد یا خالی است."})
    products = [p for p in _visible_products() if p.get("collection") == slug]
    start = (page - 1) * page_size
    return {"ok": True, "collection": {"slug": slug, "count": len(products)}, "items": [public_product(p) for p in products[start:start + page_size]], "total": len(products)}


@router.get("/public/facets")
def facets():
    return {"ok": True, "facets": build_facets(_visible_products())}


@router.get("/public/sort-options")
def sort_options():
    return {"ok": True, "options": SORT_OPTIONS, "priceSortEnabled": False, "note": "برچسب‌های انگلیسی حذف شده‌اند؛ مرتب‌سازی قیمت برای مهمان غیرفعال است."}


@router.get("/public/gold/quote")
def public_gold_quote(
    request: Request,
    weight_g: float = Query(gt=0),
    purity: float = Query(default=750, gt=0, le=1000),
    currency: str = "IRT",
    making_charge_pct: float | None = Query(default=None, ge=0, le=500),
    tax_pct: float | None = Query(default=None, ge=0, le=100),
):
    settings = get_settings(request)
    try:
        quote = calculate_quote(
            weight_g=weight_g, purity=purity, making_charge_pct=making_charge_pct, tax_pct=tax_pct,
            rate_per_gram_irt=settings.gold_fixture["ratePerGramIRT"], rate_timestamp=settings.gold_fixture["rateTimestamp"],
            currency=currency, fx_rates={k: {"rateFromIRT": v["rateFromIRT"], "fixture": v["fixture"]} for k, v in FX_FIXTURES.items()},
        )
    except PricingError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code, "message": exc.message}) from exc
    return {"ok": True, "quote": quote, "fxFixture": quote["fxFixture"], "rateSource": quote["rateSource"]}


@router.get("/public/meta")
def public_meta(request: Request):
    settings = get_settings(request)
    fx = {k: {"code": v["code"], "label": v["label"], "rateFromIRT": float(v["rateFromIRT"]), "fixture": bool(v["fixture"])} for k, v in FX_FIXTURES.items()}
    return {
        "ok": True,
        "locales": [
            {"code": "fa", "label": "فارسی", "dir": "rtl"},
            {"code": "en", "label": "English", "dir": "ltr"},
            {"code": "ar", "label": "العربية", "dir": "rtl"},
            {"code": "de", "label": "Deutsch", "dir": "ltr"},
        ],
        "currencies": fx, "themes": ["dark", "light"],
        "featureFlags": settings.feature_flags,
        "integrationStatus": settings.integration_status(),
        "modules": module_descriptors(settings),
        "indexing": bool(settings.feature_flags.get("indexing")),
        "whatsapp": getattr(settings, "whatsapp_number", "989135504611"),
        "checkout": {"onlineCheckoutEnabled": bool(settings.feature_flags.get("salesPhaseCheckoutGateway")), "customerRoleNote": "مشتری حقیقی تا زمان فعال شدن فروش اینترنتی امکان پرداخت آنلاین ندارد."},
    }


@router.get("/public/products/{id_or_slug}/whatsapp")
def whatsapp_cta(request: Request, id_or_slug: str):
    p = find_product(id_or_slug)
    if not p or not is_collection_public(p.get("collection")):
        raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND"})
    return {"ok": True, "productId": p["id"], "title": p["name"], "code": p["code"], "links": _whatsapp_links(get_settings(request), p)}


@router.get("/public/recommendations")
def recommendations(product_id: str):
    base = find_product(product_id)
    if not base:
        raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND"})
    base_pub = public_product(base)
    others = [p for p in _visible_products() if str(p.get("id")) != str(base.get("id"))]
    scored = []
    for p in others:
        pub = public_product(p)
        score = 0
        if pub["collection"] == base_pub["collection"]:
            score += 2
        if set(pub["colors"]) & set(base_pub["colors"]):
            score += 1
        if "النگو" in str(pub["name"]) and "النگو" in str(base_pub["name"]):
            score += 1
        scored.append((score, pub))
    scored.sort(key=lambda item: (-item[0], item[1]["id"]))
    return {"ok": True, "strategy": "heuristic_catalog_similarity", "items": [pub for _, pub in scored[:4]]}


class ContactBody(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    phone: str = Field(min_length=7, max_length=64)
    email: str | None = None
    message: str = Field(min_length=2, max_length=4000)
    terms_accepted: bool = False
    kind: str = "contact"


@router.post("/public/contact", status_code=201)
def contact_submit(body: ContactBody, request: Request, db: Session = Depends(get_db)):
    settings = get_settings(request)
    allowed, retry = request.app.state.limiter.hit(f"contact:{_client_ip(request)}", 5, 900)
    if not allowed:
        raise HTTPException(status_code=429, detail={"code": "RATE_LIMITED", "retryAfter": retry}, headers={"Retry-After": str(retry)})
    if not body.terms_accepted:
        raise HTTPException(status_code=422, detail={"code": "terms_required", "message": "پذیرش قوانین برای ارسال فرم لازم است."})
    if body.kind not in ("contact", "jobs", "branch"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_KIND"})
    row = ContactSubmission(kind=body.kind, name=body.name, phone=body.phone, email=body.email, message=body.message, terms_accepted=True)
    db.add(row)
    db.flush()
    ticket = f"TKT-{row.id:06d}"
    add_audit(db, actor=None, action="contact.submitted", resource="contact", resource_id=ticket, details={"kind": body.kind, "termsAccepted": True}, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "ticket": ticket, "id": row.id, "stored": True, "emailSent": False, "emailConfigured": settings.key_present("smtp"), "sender": settings.email_from}


class AnalyticsBody(BaseModel):
    event: str
    path: str | None = None
    sessionId: str | None = None
    props: dict[str, Any] | None = None


@router.post("/public/analytics/events", status_code=202)
def analytics_event(body: AnalyticsBody, request: Request, db: Session = Depends(get_db), user: User | None = Depends(get_optional_user)):
    settings = get_settings(request)
    if body.event not in ALLOWED_ANALYTICS_EVENTS:
        raise HTTPException(status_code=422, detail={"code": "EVENT_NOT_ALLOWED", "allowed": sorted(ALLOWED_ANALYTICS_EVENTS)})
    if not settings.feature_flags.get("analyticsHooks", True):
        return JSONResponse(status_code=202, content={"ok": True, "stored": False, "reason": "ANALYTICS_DISABLED"})
    row = AnalyticsEvent(event_name=body.event, user_id=user.id if user else None, session_id=body.sessionId, path=body.path, props=body.props or {})
    db.add(row)
    db.commit()
    return {"ok": True, "stored": True, "id": row.id}


@router.post("/public/uploads/validate")
async def upload_validate(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db), user: User = Depends(get_optional_user)):
    settings = get_settings(request)
    allowed, retry = request.app.state.limiter.hit(f"upload:{_client_ip(request)}", 20, 900)
    if not allowed:
        raise HTTPException(status_code=429, detail={"code": "RATE_LIMITED", "retryAfter": retry}, headers={"Retry-After": str(retry)})
    data = await file.read(settings.max_upload_bytes + 1)
    result = validate_upload(file.filename or "", file.content_type, data, max_bytes=settings.max_upload_bytes)
    add_audit(db, actor=user, action="upload.validated", resource="upload", details={"ok": result["ok"], "code": result.get("code"), "size": len(data)}, ip=_client_ip(request))
    db.commit()
    if not result["ok"]:
        raise HTTPException(status_code=422, detail={"code": result["code"], "message": result.get("message"), "stored": False})
    return {"ok": True, **result, "stored": False}


@router.get("/public/catalog-shares/{token}")
def public_catalog_share(token: str, db: Session = Depends(get_db)):
    from datetime import timezone

    share = db.query(CatalogShare).filter(CatalogShare.token == token, CatalogShare.active.is_(True)).first()
    if not share:
        raise HTTPException(status_code=404, detail={"code": "SHARE_NOT_FOUND"})
    if share.expires_at is not None:
        exp = share.expires_at if share.expires_at.tzinfo else share.expires_at.replace(tzinfo=timezone.utc)
        from ..models import utcnow

        if exp < utcnow():
            raise HTTPException(status_code=410, detail={"code": "SHARE_EXPIRED"})
    ids = {str(i) for i in (share.product_ids or [])}
    items = [public_product(p) for p in _visible_products() if not ids or str(p.get("id")) in ids]
    return {"ok": True, "title": share.title, "items": items, "shareToken": share.token}


@router.get("/public/products/{id_or_slug}/qr.svg")
def product_qr(id_or_slug: str, request: Request):
    import segno

    p = find_product(id_or_slug)
    if not p or not is_collection_public(p.get("collection")):
        raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND"})
    base = getattr(get_settings(request), "public_site_url", CANONICAL_ORIGIN).rstrip("/")
    url = f"{base}/product/{p['id']}/"
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=4, border=2)
    return Response(content=buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


# ---------------- compatibility endpoints: guest never sees wholesale prices ----------------

def _store_product_guest(p: dict) -> dict:
    pub = public_product(p)
    return {
        "id": p.get("id"), "name": p.get("name"), "slug": p.get("slug"),
        "code": p.get("code"),
        "prices": {"price": None, "regular_price": None, "sale_price": None, "currency_code": "IRT", "price_visibility": "login_required"},
        "weight": p.get("weightG"), "images": p.get("gallery") or [],
        "price_visibility": "login_required",
    }


@router.get("/public/org-customer-permissions")
def customer_permission_review():
    from ..rbac import ROLE_PERMISSIONS

    return {
        "ok": True, "role": "customer", "permissions": sorted(ROLE_PERMISSIONS["customer"]),
        "onlineCheckout": False,
        "allowed": ["catalog:view", "pricing_retail:view", "vto:view", "vto:create", "vto:delete", "support:view", "support:create"],
        "denied": ["pricing_wholesale:view", "orders:create", "analytics_financial:view", "users:view"],
        "note": "تا زمان فعال شدن فروش اینترنتی، مشتری حقیقی فقط کاتالوگ، پروفایل، علاقه‌مندی، پشتیبانی و پروتز مجازی خصوصی دارد.",
    }


@compat.get("/wp-json/wc/store/products")
@compat.get("/wp-json/wc/store/v1/products")
def wc_store_products(request: Request, user: User | None = Depends(get_optional_user)):
    if request.query_params.get("wholesale") and not can_view_wholesale_price(user):
        return JSONResponse(status_code=401, content={"code": "wholesale_auth_required", "message": "قیمت همکاری نیازمند احراز هویت همکاری تأییدشده است."})
    items = [_store_product_guest(p) for p in _visible_products()]
    response = JSONResponse(content=items, headers={"X-Aghigh-Price-Visibility": "login_required", "Cache-Control": "no-store"})
    return response


@compat.get("/wp-json/wc/v3/products")
def wc_v3_products(request: Request, user: User | None = Depends(get_optional_user)):
    if user is None:
        return JSONResponse(status_code=401, content={"code": "woocommerce_rest_cannot_view", "message": "Authentication required."})
    if not can_view_wholesale_price(user):
        return JSONResponse(status_code=403, content={"code": "FORBIDDEN", "price_visibility": "login_required"})
    return JSONResponse(content=[_store_product_guest(p) for p in _visible_products()], headers={"X-Aghigh-Price-Visibility": "wholesale_approved"})


class GraphQLBody(BaseModel):
    query: str = ""
    variables: dict[str, Any] | None = None


@compat.post("/graphql")
def graphql(body: GraphQLBody, request: Request, user: User | None = Depends(get_optional_user)):
    if user is None:
        return JSONResponse(status_code=401, content={"errors": [{"message": "Authentication required", "extensions": {"code": "login_required"}}], "data": None, "price_visibility": "login_required"})
    if not can_view_wholesale_price(user):
        q = (body.query or "").lower()
        if "price" in q or "wholesale" in q:
            return JSONResponse(status_code=403, content={"errors": [{"message": "Wholesale price forbidden", "extensions": {"code": "FORBIDDEN"}}], "data": None, "price_visibility": "login_required"})
        return {"data": {"products": [_store_product_guest(p) for p in _visible_products()]}, "price_visibility": "login_required"}
    return {"data": {"products": [_store_product_guest(p) for p in _visible_products()]}, "price_visibility": "wholesale_approved"}


@compat.get("/api/products")
def compat_products(request: Request, user: User | None = Depends(get_optional_user)):
    if request.query_params.get("wholesale") and not can_view_wholesale_price(user):
        return JSONResponse(status_code=401, content={"ok": False, "code": "wholesale_auth_required"})
    items = []
    for p in _visible_products():
        item = public_product(p)
        if can_view_wholesale_price(user):
            settings = get_settings(request)
            item["tradeQuote"] = calculate_quote(weight_g=p.get("weightG") or 0, rate_per_gram_irt=settings.gold_fixture["ratePerGramIRT"], rate_timestamp=settings.gold_fixture["rateTimestamp"])
        items.append(item)
    return {"ok": True, "items": items, "priceVisibility": "wholesale_approved" if can_view_wholesale_price(user) else "login_required"}


@compat.get("/api/price")
def compat_price(request: Request, product: str, user: User | None = Depends(get_optional_user)):
    if user is None:
        return JSONResponse(status_code=401, content={"ok": False, "code": "AUTH_REQUIRED", "price_visibility": "login_required"})
    if not can_view_wholesale_price(user):
        return JSONResponse(status_code=403, content={"ok": False, "code": "FORBIDDEN", "price_visibility": "login_required"})
    p = find_product(product)
    if not p:
        raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND"})
    settings = get_settings(request)
    quote = calculate_quote(weight_g=p.get("weightG") or 0, rate_per_gram_irt=settings.gold_fixture["ratePerGramIRT"], rate_timestamp=settings.gold_fixture["rateTimestamp"])
    return {"ok": True, "productId": p["id"], "code": p["code"], "quote": quote, "rateSource": quote["rateSource"]}


class SimpleContactBody(BaseModel):
    name: str = Field(min_length=2)
    phone: str = Field(min_length=7)
    message: str = Field(min_length=2)
    terms_accepted: bool = False


@compat.post("/api/contact")
def compat_contact(body: SimpleContactBody, request: Request, db: Session = Depends(get_db)):
    return contact_submit(ContactBody(**body.model_dump(), kind="contact"), request, db)


@compat.get("/api/search")
def compat_search(q: str = "", request: Request = None):
    needle = (q or "").strip().lower()
    products = load_products()
    populated = sorted({p.get("collection") for p in products if p.get("collection")})
    hay = []
    for p in products:
        hay.append({"title": p.get("name"), "type": "product", "url": f"/product/{p.get('slug')}/", "image": p.get("image"), "meta": f"کد {p.get('code')}" if p.get("code") else "کد ثبت نشده"})
    for slug in populated:
        hay.append({"title": slug, "type": "collection", "url": f"/collection/{slug}/", "image": "", "meta": ""})
    for title in ["درباره ما", "نمایندگی‌ها", "ارتباط با ما", "پرسش‌های متداول"]:
        hay.append({"title": title, "type": "page", "url": "#", "image": "", "meta": ""})
    results = [x for x in hay if needle and needle in str(x.get("title", "")).lower()] if needle else []
    return {"query": q or "", "results": results, "count": len(results)}


@compat.post("/api/analytics/events", status_code=202)
def compat_analytics_events(request: Request, db: Session = Depends(get_db)):
    return {"ok": True, "stored": "remote"}


@compat.get("/api/analytics/counters")
def compat_analytics_counters():
    return {"ok": True, "persistent": False, "logEnabled": False, "total": 0, "byType": {}, "updatedAt": None, "contactSubmissions": 0, "formSubmissions": 0, "logFile": "", "counterFile": ""}


@compat.post("/api/upload")
def compat_upload(body: dict, request: Request):
    import base64 as _b64
    filename = str(body.get("filename") or "")
    mime = str(body.get("mime") or "")
    size = int(body.get("size") or 0)
    raw = str(body.get("base64") or "")
    try:
        data = _b64.b64decode(raw.split(",")[-1], validate=True)
    except Exception:
        return {"ok": False, "code": "INVALID_BASE64", "message": "محتوای base64 نامعتبر است."}
    from ..uploads import validate_upload
    settings = get_settings(request)
    result = validate_upload(filename, mime, data, max_bytes=settings.max_upload_bytes)
    return {"ok": result.get("ok", False), **result, "stored": False}
