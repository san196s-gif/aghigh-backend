"""Central CRM: profiles, tickets, complaints, follow-ups, loyalty, discounts, alerts, CSAT, behavior summary."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..deps import get_db, get_settings, require_permission
from ..models import (
    AlertNotification, AnalyticsEvent, Complaint, ContactSubmission, Discount, FollowUp, LoyaltyAccount,
    Order, Ticket, User, utcnow,
)
from ..rbac import ROLE_FAMILY, has_permission
from ..services import add_audit

router = APIRouter(prefix="/api/v1/crm", tags=["crm"])


def _ip(request: Request) -> str:
    return request.client.host if request.client else None


def _is_staff(user: User) -> bool:
    return ROLE_FAMILY.get(user.role_key) not in ("customer", "retail") and has_permission(user.role_key, "support:view")


def _ticket_public(t: Ticket) -> dict:
    return {"id": t.id, "userId": t.user_id, "subject": t.subject, "body": t.body, "status": t.status, "priority": t.priority, "assignedTo": t.assigned_to, "createdAt": t.created_at.isoformat(), "updatedAt": t.updated_at.isoformat()}


class TicketBody(BaseModel):
    subject: str = Field(min_length=2, max_length=255)
    body: str = Field(min_length=2, max_length=4000)
    priority: str = "normal"
    user_id: int | None = None


@router.post("/tickets", status_code=201)
def create_ticket(body: TicketBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("support:create"))):
    target_user = user.id
    if body.user_id and body.user_id != user.id:
        if not has_permission(user.role_key, "crm:edit"):
            raise HTTPException(status_code=403, detail={"code": "FORBIDDEN"})
        target_user = body.user_id
    if body.priority not in ("low", "normal", "high", "urgent"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_PRIORITY"})
    t = Ticket(user_id=target_user, subject=body.subject, body=body.body, priority=body.priority, status="open")
    db.add(t)
    db.flush()
    add_audit(db, actor=user, action="crm.ticket_created", resource="ticket", resource_id=t.id, details={"priority": t.priority}, ip=_ip(request))
    db.commit()
    return {"ok": True, "ticket": _ticket_public(t)}


@router.get("/tickets")
def list_tickets(status: str | None = None, db: Session = Depends(get_db), user: User = Depends(require_permission("support:view"))):
    q = db.query(Ticket)
    if not _is_staff(user):
        q = q.filter(Ticket.user_id == user.id)
    if status:
        q = q.filter(Ticket.status == status)
    rows = q.order_by(Ticket.id.desc()).all()
    return {"ok": True, "tickets": [_ticket_public(t) for t in rows], "scopedToOwn": not _is_staff(user)}


class TicketPatch(BaseModel):
    status: str | None = None
    assigned_to: int | None = None
    priority: str | None = None


@router.patch("/tickets/{ticket_id}")
def update_ticket(ticket_id: int, body: TicketPatch, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("support:edit"))):
    t = db.get(Ticket, ticket_id)
    if not t:
        raise HTTPException(status_code=404, detail={"code": "TICKET_NOT_FOUND"})
    if body.status is not None:
        if body.status not in ("open", "in_progress", "resolved", "closed"):
            raise HTTPException(status_code=422, detail={"code": "INVALID_STATUS"})
        t.status = body.status
    if body.assigned_to is not None:
        t.assigned_to = body.assigned_to
    if body.priority is not None:
        t.priority = body.priority
    t.updated_at = utcnow()
    add_audit(db, actor=user, action="crm.ticket_updated", resource="ticket", resource_id=t.id, details=body.model_dump(exclude_none=True), ip=_ip(request))
    db.commit()
    return {"ok": True, "ticket": _ticket_public(t)}


class ComplaintBody(BaseModel):
    subject: str = Field(min_length=2, max_length=255)
    body: str = Field(min_length=2, max_length=4000)
    order_code: str | None = None
    user_id: int | None = None


def _complaint_public(c: Complaint) -> dict:
    return {"id": c.id, "userId": c.user_id, "orderCode": c.order_code, "subject": c.subject, "body": c.body, "status": c.status, "resolution": c.resolution, "createdAt": c.created_at.isoformat()}


@router.post("/complaints", status_code=201)
def create_complaint(body: ComplaintBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("support:create"))):
    target = user.id
    if body.user_id and body.user_id != user.id:
        if not has_permission(user.role_key, "crm:edit"):
            raise HTTPException(status_code=403, detail={"code": "FORBIDDEN"})
        target = body.user_id
    c = Complaint(user_id=target, order_code=body.order_code, subject=body.subject, body=body.body, status="open")
    db.add(c)
    db.flush()
    add_audit(db, actor=user, action="crm.complaint_created", resource="complaint", resource_id=c.id, ip=_ip(request))
    db.commit()
    return {"ok": True, "complaint": _complaint_public(c)}


@router.get("/complaints")
def list_complaints(db: Session = Depends(get_db), user: User = Depends(require_permission("support:view"))):
    q = db.query(Complaint)
    if not _is_staff(user):
        q = q.filter(Complaint.user_id == user.id)
    return {"ok": True, "complaints": [_complaint_public(c) for c in q.order_by(Complaint.id.desc()).all()]}


class ComplaintPatch(BaseModel):
    status: str | None = None
    resolution: str | None = None


@router.patch("/complaints/{complaint_id}")
def update_complaint(complaint_id: int, body: ComplaintPatch, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("support:edit"))):
    c = db.get(Complaint, complaint_id)
    if not c:
        raise HTTPException(status_code=404, detail={"code": "COMPLAINT_NOT_FOUND"})
    if body.status is not None:
        if body.status not in ("open", "in_review", "resolved", "rejected"):
            raise HTTPException(status_code=422, detail={"code": "INVALID_STATUS"})
        c.status = body.status
    if body.resolution is not None:
        c.resolution = body.resolution
    add_audit(db, actor=user, action="crm.complaint_updated", resource="complaint", resource_id=c.id, details=body.model_dump(exclude_none=True), ip=_ip(request))
    db.commit()
    return {"ok": True, "complaint": _complaint_public(c)}


class FollowUpBody(BaseModel):
    user_id: int | None = None
    channel: str = "in-app"
    due_in_hours: int | None = Field(default=None, ge=1, le=24 * 365)
    note: str = Field(min_length=2, max_length=2000)


@router.post("/followups", status_code=201)
def create_followup(body: FollowUpBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("crm:create"))):
    if body.channel not in ("in-app", "sms", "email", "call"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_CHANNEL"})
    target = body.user_id or user.id
    f = FollowUp(user_id=target, channel=body.channel, due_at=utcnow() + timedelta(hours=body.due_in_hours) if body.due_in_hours else None, note=body.note, status="open")
    db.add(f)
    db.flush()
    add_audit(db, actor=user, action="crm.followup_created", resource="followup", resource_id=f.id, details={"channel": f.channel}, ip=_ip(request))
    db.commit()
    return {"ok": True, "followUp": {"id": f.id, "userId": f.user_id, "channel": f.channel, "status": f.status, "dueAt": f.due_at.isoformat() if f.due_at else None, "note": f.note}}


@router.get("/followups")
def list_followups(db: Session = Depends(get_db), user: User = Depends(require_permission("crm:view"))):
    rows = db.query(FollowUp).order_by(FollowUp.id.desc()).all()
    return {"ok": True, "followUps": [{"id": f.id, "userId": f.user_id, "channel": f.channel, "status": f.status, "dueAt": f.due_at.isoformat() if f.due_at else None, "note": f.note} for f in rows]}


class FollowUpPatch(BaseModel):
    status: str


@router.patch("/followups/{followup_id}")
def update_followup(followup_id: int, body: FollowUpPatch, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("crm:edit"))):
    f = db.get(FollowUp, followup_id)
    if not f:
        raise HTTPException(status_code=404, detail={"code": "FOLLOWUP_NOT_FOUND"})
    if body.status not in ("open", "done", "cancelled"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_STATUS"})
    f.status = body.status
    db.commit()
    return {"ok": True, "id": f.id, "status": f.status}


@router.post("/loyalty/{user_id}/points")
def adjust_loyalty(user_id: int, request: Request, points: int, db: Session = Depends(get_db), user: User = Depends(require_permission("crm:approve"))):
    account = db.query(LoyaltyAccount).filter(LoyaltyAccount.user_id == user_id).first()
    if not account:
        account = LoyaltyAccount(user_id=user_id, points=0, tier="base")
        db.add(account)
    account.points = max(0, account.points + points)
    account.tier = "gold" if account.points >= 1000 else "silver" if account.points >= 300 else "base"
    account.updated_at = utcnow()
    add_audit(db, actor=user, action="crm.loyalty_adjusted", resource="loyalty", resource_id=user_id, details={"delta": points, "points": account.points}, ip=_ip(request))
    db.commit()
    return {"ok": True, "userId": user_id, "points": account.points, "tier": account.tier}


@router.get("/loyalty/{user_id}")
def get_loyalty(user_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission("crm:view"))):
    if user_id != user.id and not has_permission(user.role_key, "crm:view"):
        raise HTTPException(status_code=403, detail={"code": "FORBIDDEN"})
    account = db.query(LoyaltyAccount).filter(LoyaltyAccount.user_id == user_id).first()
    return {"ok": True, "userId": user_id, "points": account.points if account else 0, "tier": account.tier if account else "base"}


class DiscountBody(BaseModel):
    code: str = Field(min_length=2, max_length=64)
    percent: int = Field(ge=1, le=90)
    target_role: str | None = None
    expires_in_days: int | None = Field(default=None, ge=1, le=365)


@router.post("/discounts", status_code=201)
def create_discount(body: DiscountBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("crm:create"))):
    if db.query(Discount).filter(Discount.code == body.code).first():
        raise HTTPException(status_code=409, detail={"code": "DISCOUNT_EXISTS"})
    d = Discount(code=body.code, percent=body.percent, target_role=body.target_role, active=True, expires_at=utcnow() + timedelta(days=body.expires_in_days) if body.expires_in_days else None, created_by=user.id)
    db.add(d)
    db.flush()
    add_audit(db, actor=user, action="crm.discount_created", resource="discount", resource_id=d.id, details={"code": d.code, "percent": d.percent}, ip=_ip(request))
    db.commit()
    return {"ok": True, "discount": {"id": d.id, "code": d.code, "percent": d.percent, "targetRole": d.target_role, "active": d.active, "expiresAt": d.expires_at.isoformat() if d.expires_at else None}}


@router.get("/discounts")
def list_discounts(db: Session = Depends(get_db), user: User = Depends(require_permission("crm:view"))):
    return {"ok": True, "discounts": [{"id": d.id, "code": d.code, "percent": d.percent, "targetRole": d.target_role, "active": d.active, "expiresAt": d.expires_at.isoformat() if d.expires_at else None} for d in db.query(Discount).order_by(Discount.id.desc()).all()]}


class AlertBody(BaseModel):
    user_id: int | None = None
    channel: str = "in-app"
    subject: str = Field(min_length=2, max_length=255)
    body: str = Field(min_length=2, max_length=4000)


@router.post("/alerts", status_code=201)
def create_alert(body: AlertBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("crm:create"))):
    settings = get_settings(request)
    if body.channel not in ("in-app", "sms", "email"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_CHANNEL"})
    status = "stored"
    code = None
    if body.channel == "sms" and not settings.key_present("sms"):
        status, code = "blocked_missing_key", "NEEDS_SMS_KEY"
    if body.channel == "email" and not settings.key_present("smtp"):
        status, code = "blocked_missing_key", "NEEDS_SMTP_KEY"
    if body.channel == "sms" and settings.key_present("sms"):
        status, code = "blocked_missing_key", "SMS_ADAPTER_NOT_IMPLEMENTED"
    if body.channel == "email" and settings.key_present("smtp"):
        status, code = "blocked_missing_key", "SMTP_ADAPTER_NOT_IMPLEMENTED"
    a = AlertNotification(user_id=body.user_id or user.id, channel=body.channel, subject=body.subject, body=body.body, status=status, code=code)
    db.add(a)
    db.flush()
    add_audit(db, actor=user, action="crm.alert_created", resource="alert", resource_id=a.id, details={"channel": a.channel, "status": status, "code": code}, ip=_ip(request))
    db.commit()
    return {"ok": True, "alert": {"id": a.id, "channel": a.channel, "status": a.status, "code": a.code, "delivered": status == "sent", "note": "پیام درون‌برنامه‌ای ذخیره شد." if status == "stored" or status == "blocked_missing_key" else ""}}


@router.get("/alerts")
def list_alerts(db: Session = Depends(get_db), user: User = Depends(require_permission("crm:view"))):
    rows = db.query(AlertNotification).order_by(AlertNotification.id.desc()).all()
    return {"ok": True, "alerts": [{"id": a.id, "userId": a.user_id, "channel": a.channel, "subject": a.subject, "status": a.status, "code": a.code, "createdAt": a.created_at.isoformat()} for a in rows]}


@router.get("/contacts")
def list_contacts(db: Session = Depends(get_db), user: User = Depends(require_permission("crm:view"))):
    rows = db.query(ContactSubmission).order_by(ContactSubmission.id.desc()).all()
    return {"ok": True, "contacts": [{"id": r.id, "kind": r.kind, "name": r.name, "phone": r.phone, "email": r.email, "message": r.message, "termsAccepted": r.terms_accepted, "createdAt": r.created_at.isoformat()} for r in rows]}


@router.get("/profiles")
def list_profiles(db: Session = Depends(get_db), user: User = Depends(require_permission("crm:view"))):
    rows = db.query(User).order_by(User.id.asc()).all()
    counts = defaultdict(int)
    for t in db.query(Ticket).all():
        counts[t.user_id] += 1
    return {"ok": True, "profiles": [
        {"id": u.id, "fullName": u.full_name, "email": u.email, "mobile": u.mobile, "role": u.role_key, "status": u.status, "businessName": u.business_name, "province": u.province, "tickets": counts.get(u.id, 0), "createdAt": u.created_at.isoformat()}
        for u in rows
    ]}


class HistoryView(BaseModel):
    pass


@router.get("/profiles/{user_id}/history")
def profile_history(user_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission("crm:view"))):
    if user_id != user.id and not has_permission(user.role_key, "crm:view"):
        raise HTTPException(status_code=403, detail={"code": "FORBIDDEN"})
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail={"code": "USER_NOT_FOUND"})
    return {
        "ok": True, "userId": user_id,
        "tickets": [_ticket_public(t) for t in db.query(Ticket).filter(Ticket.user_id == user_id).all()],
        "complaints": [_complaint_public(c) for c in db.query(Complaint).filter(Complaint.user_id == user_id).all()],
        "followUps": [{"id": f.id, "channel": f.channel, "status": f.status, "note": f.note} for f in db.query(FollowUp).filter(FollowUp.user_id == user_id).all()],
        "orders": [{"id": o.id, "code": o.code, "status": o.status, "totalIRT": o.total_irt} for o in db.query(Order).filter(Order.customer_id == user_id).all()],
    }


class CsatBody(BaseModel):
    score: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=2000)
    ticket_id: int | None = None


@router.post("/csat", status_code=201)
def submit_csat(body: CsatBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("support:create"))):
    ev = AnalyticsEvent(event_name="csat_submitted", user_id=user.id, props={"score": body.score, "comment": body.comment, "ticketId": body.ticket_id})
    db.add(ev)
    db.commit()
    return {"ok": True, "recorded": True}


@router.get("/csat/summary")
def csat_summary(db: Session = Depends(get_db), user: User = Depends(require_permission("crm:view"))):
    rows = db.query(AnalyticsEvent).filter(AnalyticsEvent.event_name == "csat_submitted").all()
    scores = [int((r.props or {}).get("score")) for r in rows if (r.props or {}).get("score") is not None]
    return {"ok": True, "responses": len(scores), "average": round(sum(scores) / len(scores), 2) if scores else None, "scale": "1-5"}


@router.get("/behavior/summary")
def behavior_summary(db: Session = Depends(get_db), user: User = Depends(require_permission("crm:view"))):
    rows = db.query(AnalyticsEvent).all()
    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        counts[r.event_name] += 1
    return {"ok": True, "totalEvents": len(rows), "byEvent": dict(sorted(counts.items())), "dataAvailable": len(rows) > 0}
