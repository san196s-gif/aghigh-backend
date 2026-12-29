"""AI suite: all AI endpoints are gated by real keys; no key means 503 NEEDS_ASSETS_OR_KEYS. Human-approved copy."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..deps import get_db, get_settings, require_any_permission, require_permission
from ..models import CopyDraft, User, utcnow
from ..services import add_audit

router = APIRouter(prefix="/api/v1", tags=["ai"])


def _ai_guard(settings, flag: str, feature: str):
    if not settings.feature_flags.get(flag) or not settings.key_present("ai"):
        raise HTTPException(status_code=503, detail={
            "code": "NEEDS_ASSETS_OR_KEYS", "feature": feature,
            "flagEnabled": bool(settings.feature_flags.get(flag)),
            "missingKeys": [] if settings.key_present("ai") else ["ai"],
            "requiredEnv": "AI_API_KEY",
            "message": "این قابلیت هوش مصنوعی تا تنظیم کلید واقعی سرویس غیرفعال است.",
        })
    # Key + flag exist but this build has no verified provider adapter; never fabricate a response.
    raise HTTPException(status_code=501, detail={
        "code": "AI_PROVIDER_ADAPTER_NOT_IMPLEMENTED", "feature": feature,
        "message": "کلید تنظیم شده اما اتصال به ارائه‌دهنده هوش مصنوعی در این نسخه آزمون نشده است.",
    })


class AiTextBody(BaseModel):
    q: str | None = None
    message: str | None = None
    prompt: str | None = None
    product_id: str | None = None


@router.post("/ai/search")
def ai_search(body: AiTextBody, request: Request):
    _ai_guard(get_settings(request), "aiSearch", "aiSearch")


@router.post("/ai/assistant")
def visitor_assistant(body: AiTextBody, request: Request):
    _ai_guard(get_settings(request), "aiAssistant", "aiAssistant")


@router.post("/ai/role-assistant")
def role_assistant(body: AiTextBody, request: Request, user: User = Depends(require_permission("ai:view"))):
    _ai_guard(get_settings(request), "aiAssistant", "roleScopedAssistant")


@router.post("/ai/visual-search")
def visual_search(body: AiTextBody, request: Request):
    _ai_guard(get_settings(request), "aiSearch", "visualSimilaritySearch")


@router.post("/ai/design")
def ai_design(body: AiTextBody, request: Request, user: User = Depends(require_permission("vto:create"))):
    _ai_guard(get_settings(request), "aiDesignStudio", "aiDesignStudio")


class CopyDraftBody(BaseModel):
    product_id: int | None = None
    kind: str = Field(default="product_copy", max_length=64)
    content: str | None = Field(default=None, max_length=8000)
    generate: bool = False


@router.post("/crm/copy-drafts", status_code=201)
def create_copy_draft(body: CopyDraftBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_any_permission("content:create", "ai:create"))):
    settings = get_settings(request)
    if body.generate:
        _ai_guard(settings, "aiAssistant", "humanApprovedCopy")
    if not body.content or len(body.content.strip()) < 5:
        raise HTTPException(status_code=422, detail={"code": "CONTENT_REQUIRED", "message": "متن پیش‌نویس لازم است یا تولید هوش مصنوعی فعال شود."})
    draft = CopyDraft(product_id=body.product_id, kind=body.kind, content=body.content.strip(), status="draft", created_by=user.id, created_at=utcnow())
    db.add(draft)
    db.flush()
    add_audit(db, actor=user, action="content.draft_created", resource="copy_draft", resource_id=draft.id, details={"kind": draft.kind, "productId": draft.product_id}, ip=request.client.host if request.client else None)
    db.commit()
    return {"ok": True, "draft": _draft_public(draft), "requiresHumanApproval": True}


def _draft_public(d: CopyDraft) -> dict:
    return {
        "id": d.id, "productId": d.product_id, "kind": d.kind, "content": d.content, "status": d.status,
        "createdBy": d.created_by, "approvedBy": d.approved_by, "createdAt": d.created_at.isoformat(),
        "approvedAt": d.approved_at.isoformat() if d.approved_at else None, "humanApproved": d.status == "approved",
    }


@router.get("/crm/copy-drafts")
def list_copy_drafts(db: Session = Depends(get_db), user: User = Depends(require_any_permission("content:view", "ai:view"))):
    rows = db.query(CopyDraft).order_by(CopyDraft.id.desc()).all()
    return {"ok": True, "drafts": [_draft_public(d) for d in rows]}


class DraftDecisionBody(BaseModel):
    decision: str = "approve"


@router.post("/crm/copy-drafts/{draft_id}/approve")
def approve_copy_draft(draft_id: int, body: DraftDecisionBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("content:approve"))):
    draft = db.get(CopyDraft, draft_id)
    if not draft:
        raise HTTPException(status_code=404, detail={"code": "DRAFT_NOT_FOUND"})
    if draft.status != "draft":
        raise HTTPException(status_code=409, detail={"code": "DRAFT_ALREADY_DECIDED", "status": draft.status})
    if body.decision not in ("approve", "reject"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_DECISION"})
    draft.status = "approved" if body.decision == "approve" else "rejected"
    draft.approved_by = user.id
    draft.approved_at = utcnow()
    add_audit(db, actor=user, action=f"content.draft_{draft.status}", resource="copy_draft", resource_id=draft.id, details={"approvedBy": user.id, "approverRole": user.role_key}, ip=request.client.host if request.client else None)
    db.commit()
    return {"ok": True, "draft": _draft_public(draft)}
