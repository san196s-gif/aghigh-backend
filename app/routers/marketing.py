"""Marketing & international: shareable catalogs, B2B PDF, QR (public), campaigns, referrals, conversion, social gate."""
from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..deps import get_db, get_settings, require_permission
from ..models import AnalyticsEvent, Campaign, CatalogShare, Referral, User, utcnow
from ..pdf_catalog import PdfFontError, build_catalog_pdf
from ..services import add_audit, is_collection_public, load_products, public_product

router = APIRouter(prefix="/api/v1/marketing", tags=["marketing"])


def _ip(request: Request) -> str:
    return request.client.host if request.client else None


class ShareBody(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    product_ids: list[int] = []
    expires_in_days: int | None = Field(default=None, ge=1, le=365)


@router.post("/shares", status_code=201)
def create_share(body: ShareBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("catalog_share:create"))):
    token = secrets.token_urlsafe(18)
    share = CatalogShare(
        token=token, title=body.title, created_by=user.id, product_ids=body.product_ids, active=True,
        expires_at=utcnow() + timedelta(days=body.expires_in_days) if body.expires_in_days else None,
    )
    db.add(share)
    db.flush()
    add_audit(db, actor=user, action="marketing.share_created", resource="catalog_share", resource_id=share.id, details={"products": len(body.product_ids)}, ip=_ip(request))
    db.commit()
    return {"ok": True, "share": {"id": share.id, "token": token, "title": share.title, "products": share.product_ids, "active": True, "expiresAt": share.expires_at.isoformat() if share.expires_at else None, "url": f"/api/v1/public/catalog-shares/{token}"}}


@router.get("/shares")
def list_shares(db: Session = Depends(get_db), user: User = Depends(require_permission("catalog_share:view"))):
    rows = db.query(CatalogShare).order_by(CatalogShare.id.desc()).all()
    return {"ok": True, "shares": [{"id": s.id, "token": s.token, "title": s.title, "products": s.product_ids, "active": s.active, "expiresAt": s.expires_at.isoformat() if s.expires_at else None} for s in rows]}


@router.get("/catalog.pdf")
def catalog_pdf(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("catalog_share:create"))):
    products = [p for p in load_products() if is_collection_public(p.get("collection"))]
    try:
        pdf = build_catalog_pdf([public_product(p) for p in products])
    except PdfFontError as exc:
        raise HTTPException(status_code=503, detail={"code": "PDF_FONT_UNAVAILABLE", "message": str(exc)}) from exc
    add_audit(db, actor=user, action="marketing.catalog_pdf_exported", resource="catalog", details={"products": len(products)}, ip=_ip(request))
    db.commit()
    return Response(content=pdf, media_type="application/pdf", headers={"Content-Disposition": 'attachment; filename="aghighgold-b2b-catalog.pdf"', "Cache-Control": "no-store"})


class CampaignBody(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    channel: str = "referral"


@router.post("/campaigns", status_code=201)
def create_campaign(body: CampaignBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("marketing:create"))):
    c = Campaign(name=body.name, channel=body.channel, status="draft", created_by=user.id)
    db.add(c)
    db.flush()
    add_audit(db, actor=user, action="marketing.campaign_created", resource="campaign", resource_id=c.id, details={"channel": c.channel}, ip=_ip(request))
    db.commit()
    return {"ok": True, "campaign": {"id": c.id, "name": c.name, "channel": c.channel, "status": c.status}}


@router.get("/campaigns")
def list_campaigns(db: Session = Depends(get_db), user: User = Depends(require_permission("marketing:view"))):
    return {"ok": True, "campaigns": [{"id": c.id, "name": c.name, "channel": c.channel, "status": c.status, "createdAt": c.created_at.isoformat()} for c in db.query(Campaign).order_by(Campaign.id.desc()).all()]}


class ReferralBody(BaseModel):
    campaign_id: int | None = None
    code: str | None = Field(default=None, max_length=32)


@router.post("/referrals", status_code=201)
def create_referral(body: ReferralBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("marketing:create"))):
    code = (body.code or f"REF-{secrets.token_hex(3).upper()}").upper()
    if db.query(Referral).filter(Referral.code == code).first():
        raise HTTPException(status_code=409, detail={"code": "REFERRAL_CODE_EXISTS"})
    if body.campaign_id and not db.get(Campaign, body.campaign_id):
        raise HTTPException(status_code=404, detail={"code": "CAMPAIGN_NOT_FOUND"})
    r = Referral(code=code, owner_user_id=user.id, campaign_id=body.campaign_id, uses=0)
    db.add(r)
    db.flush()
    add_audit(db, actor=user, action="marketing.referral_created", resource="referral", resource_id=r.id, details={"code": code}, ip=_ip(request))
    db.commit()
    return {"ok": True, "referral": {"id": r.id, "code": r.code, "campaignId": r.campaign_id, "uses": r.uses}}


class ReferralTrackBody(BaseModel):
    code: str
    session_id: str | None = None


@router.post("/referrals/track")
def track_referral(body: ReferralTrackBody, request: Request, db: Session = Depends(get_db)):
    r = db.query(Referral).filter(Referral.code == body.code.upper()).first()
    if not r:
        raise HTTPException(status_code=404, detail={"code": "REFERRAL_NOT_FOUND"})
    r.uses += 1
    db.add(AnalyticsEvent(event_name="referral_tracked", session_id=body.session_id, props={"code": r.code, "referralId": r.id}))
    db.commit()
    return {"ok": True, "code": r.code, "uses": r.uses}


@router.get("/conversion/summary")
def conversion_summary(db: Session = Depends(get_db), user: User = Depends(require_permission("marketing:view"))):
    rows = db.query(AnalyticsEvent).all()
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.event_name] = counts.get(r.event_name, 0) + 1
    visits = counts.get("page_view", 0) + counts.get("product_view", 0)
    purchases = counts.get("purchase", 0)
    rate = round(purchases / visits, 4) if visits else None
    return {
        "ok": True, "dataAvailable": len(rows) > 0, "counts": counts,
        "visits": visits, "purchases": purchases, "conversionRate": rate,
        "referralTracks": counts.get("referral_tracked", 0),
        "note": "Conversion is computed only from stored real events; no event is fabricated.",
    }


class SocialPublishBody(BaseModel):
    text: str = Field(min_length=2, max_length=4000)
    channel: str = "instagram"


@router.post("/social/publish")
def social_publish(body: SocialPublishBody, request: Request, user: User = Depends(require_permission("marketing:edit"))):
    settings = get_settings(request)
    if not settings.feature_flags.get("socialPublishing") or not settings.key_present("social"):
        raise HTTPException(status_code=503, detail={"code": "NEEDS_ASSETS_OR_KEYS", "feature": "socialPublishing", "missingKeys": ["social"], "requiredEnv": "SOCIAL_PUBLISH_API_KEY", "message": "انتشار خودکار شبکه‌های اجتماعی تا تنظیم کلید واقعی غیرفعال است."})
    raise HTTPException(status_code=501, detail={"code": "SOCIAL_ADAPTER_NOT_IMPLEMENTED", "message": "کلید تنظیم شده اما اتصال به شبکه اجتماعی در این نسخه آزمون نشده است."})
