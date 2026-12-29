"""Auth, 50-role RBAC administration, invites, multi-step approvals, immutable audit, settings."""
from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..deps import get_db, get_optional_user, get_settings, require_permission
from ..models import ApprovalRequest, AuditLog, Invite, PlatformSetting, User, utcnow
from ..rbac import (
    ALL_ROLES, ALL_ACTIONS, GUEST_PERMISSIONS, ROLE_FAMILIES, ROLE_META, ROLE_TITLES_FA,
    is_known_role, role_permissions, serializable_roles,
)
from ..security import create_access_token, hash_password, verify_password
from ..services import add_audit, verify_audit_chain

router = APIRouter(prefix="/api/v1", tags=["auth"])


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _user_public(user: User) -> dict:
    return {
        "id": user.id, "email": user.email, "mobile": user.mobile, "full_name": user.full_name,
        "role": user.role_key, "status": user.status, "authProvider": user.auth_provider,
        "businessName": user.business_name, "tradeLicense": user.trade_license, "province": user.province,
        "permissions": sorted(role_permissions(user.role_key)),
    }


def _get_toggles(request: Request, db: Session) -> dict:
    settings = get_settings(request)
    row = db.get(PlatformSetting, "auth_toggles")
    stored = row.value if row else {}
    toggles = {
        "standalone": bool(stored.get("standalone", True)),
        "otp": bool(stored.get("otp", settings.feature_flags.get("otpLogin", True))),
        "google": bool(stored.get("google", settings.feature_flags.get("googleAuth", False))),
    }
    return toggles


class RegisterBody(BaseModel):
    email: EmailStr | None = None
    mobile: str | None = None
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = None


class WholesaleRegisterBody(BaseModel):
    email: EmailStr | None = None
    mobile: str = Field(min_length=7, max_length=32)
    password: str = Field(min_length=8, max_length=128)
    business_name: str = Field(min_length=2, max_length=255)
    trade_license: str = Field(min_length=2, max_length=128)
    province: str | None = None
    full_name: str | None = None


class LoginBody(BaseModel):
    identifier: str
    password: str


class OtpRequestBody(BaseModel):
    mobile: str = Field(min_length=7, max_length=32)


class OtpVerifyBody(BaseModel):
    mobile: str = Field(min_length=7, max_length=32)
    code: str = Field(min_length=4, max_length=8)


class GoogleBody(BaseModel):
    id_token: str


class PasswordResetBody(BaseModel):
    email: EmailStr


class InviteAcceptBody(BaseModel):
    token: str
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = None


class TogglesBody(BaseModel):
    standalone: bool | None = None
    otp: bool | None = None
    google: bool | None = None


class CreateUserBody(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role_key: str
    status: str = "active"
    full_name: str | None = None


class RoleUpdateBody(BaseModel):
    role_key: str | None = None
    status: str | None = None


class InviteBody(BaseModel):
    email: EmailStr
    role_key: str
    expires_hours: int = Field(default=48, ge=1, le=720)


class ApprovalCreateBody(BaseModel):
    kind: str
    payload: dict[str, Any] = {}
    steps: list[str]


class ApprovalDecisionBody(BaseModel):
    decision: str  # approve | reject
    note: str | None = None


def _audit(db: Session, request: Request, actor, action: str, resource: str, resource_id=None, details=None):
    add_audit(db, actor=actor, action=action, resource=resource, resource_id=resource_id, details=details, ip=_client_ip(request))


# ---------------- public auth ----------------

@router.post("/auth/register", status_code=201)
def register(body: RegisterBody, request: Request, db: Session = Depends(get_db)):
    if not body.email and not body.mobile:
        raise HTTPException(status_code=422, detail={"code": "EMAIL_OR_MOBILE_REQUIRED", "message": "ایمیل یا شماره موبایل لازم است."})
    if body.email and db.query(User).filter(User.email == body.email).first():
        raise HTTPException(status_code=409, detail={"code": "EMAIL_EXISTS", "message": "این ایمیل قبلاً ثبت شده است."})
    if body.mobile and db.query(User).filter(User.mobile == body.mobile).first():
        raise HTTPException(status_code=409, detail={"code": "MOBILE_EXISTS", "message": "این شماره قبلاً ثبت شده است."})
    user = User(
        email=body.email, mobile=body.mobile, password_hash=hash_password(body.password),
        full_name=body.full_name, role_key="customer", status="active", auth_provider="standalone",
    )
    db.add(user)
    db.flush()
    _audit(db, request, user, "auth.register", "user", user.id)
    db.commit()
    token = create_access_token(user, get_settings(request))
    return {"ok": True, "user": _user_public(user), "token": token, "tokenType": "bearer"}


@router.post("/auth/wholesale-register", status_code=201)
def wholesale_register(body: WholesaleRegisterBody, request: Request, db: Session = Depends(get_db)):
    settings = get_settings(request)
    allowed, retry = request.app.state.limiter.hit(f"wholesale:{_client_ip(request)}", 10, 900)
    if not allowed:
        raise HTTPException(status_code=429, detail={"code": "RATE_LIMITED", "retryAfter": retry, "message": "تعداد تلاش بیش از حد مجاز است."}, headers={"Retry-After": str(retry)})
    if body.email and db.query(User).filter(User.email == body.email).first():
        raise HTTPException(status_code=409, detail={"code": "EMAIL_EXISTS", "message": "این ایمیل قبلاً ثبت شده است."})
    if db.query(User).filter(User.mobile == body.mobile).first():
        raise HTTPException(status_code=409, detail={"code": "MOBILE_EXISTS", "message": "این شماره قبلاً ثبت شده است."})
    user = User(
        email=body.email, mobile=body.mobile, password_hash=hash_password(body.password),
        full_name=body.full_name, role_key="customer", status="pending_review",
        auth_provider="standalone", business_name=body.business_name, trade_license=body.trade_license, province=body.province,
    )
    db.add(user)
    db.flush()
    _audit(db, request, user, "auth.wholesale_registered", "user", user.id, {"status": "pending_review", "requiredFields": ["mobile", "business_name", "trade_license"]})
    db.commit()
    return {
        "ok": True, "status": "pending_review", "priceAccess": False, "userId": user.id,
        "role": "customer", "note": "ثبت‌نام نیازمند بررسی دستی پروانه کسب است؛ تا تأیید، قیمت همکاری در دسترس نیست.",
        "emailSent": False, "emailSender": settings.email_from,
    }


@router.post("/auth/login")
def login(body: LoginBody, request: Request, db: Session = Depends(get_db)):
    settings = get_settings(request)
    toggles = _get_toggles(request, db)
    if not toggles["standalone"]:
        raise HTTPException(status_code=403, detail={"code": "AUTH_MODE_DISABLED", "message": "ورود با گذرواژه غیرفعال است."})
    limit_key = f"login:{_client_ip(request)}:{body.identifier.strip().lower()}"
    limiter = request.app.state.limiter
    allowed, retry = limiter.hit(limit_key, settings.login_max_attempts, settings.login_window_seconds)
    if not allowed:
        _audit(db, request, None, "auth.login_rate_limited", "auth", body.identifier, {"retryAfter": retry})
        db.commit()
        raise HTTPException(status_code=429, detail={"code": "RATE_LIMITED", "retryAfter": retry, "message": "تعداد تلاش ورود بیش از حد مجاز است."}, headers={"Retry-After": str(retry)})
    ident = body.identifier.strip()
    user = db.query(User).filter((User.email == ident) | (User.mobile == ident)).first()
    if not user or not verify_password(body.password, user.password_hash):
        _audit(db, request, None, "auth.login_failed", "auth", ident)
        db.commit()
        raise HTTPException(status_code=401, detail={"code": "INVALID_CREDENTIALS", "message": "ایمیل/موبایل یا گذرواژه نادرست است."})
    if user.status == "suspended":
        raise HTTPException(status_code=403, detail={"code": "ACCOUNT_SUSPENDED", "message": "این حساب غیرفعال است."})
    limiter.reset(limit_key)
    _audit(db, request, user, "auth.login", "user", user.id)
    db.commit()
    return {"ok": True, "user": _user_public(user), "token": create_access_token(user, settings), "tokenType": "bearer"}


@router.post("/auth/otp/request")
def otp_request(body: OtpRequestBody, request: Request, db: Session = Depends(get_db)):
    settings = get_settings(request)
    toggles = _get_toggles(request, db)
    if not toggles["otp"]:
        raise HTTPException(status_code=403, detail={"code": "NEEDS_ASSETS_OR_KEYS", "feature": "otpLogin", "message": "ورود با کد یک‌بارمصرف غیرفعال است."})
    allowed, retry = request.app.state.limiter.hit(f"otp:{body.mobile}", 5, 900)
    if not allowed:
        raise HTTPException(status_code=429, detail={"code": "RATE_LIMITED", "retryAfter": retry, "message": "درخواست کد بیش از حد مجاز است."}, headers={"Retry-After": str(retry)})
    issued = request.app.state.otp_store.issue(body.mobile, settings.otp_ttl_seconds)
    sms_configured = settings.key_present("sms")
    payload = {
        "ok": True, "smsSent": False, "smsConfigured": sms_configured, "expiresIn": settings.otp_ttl_seconds,
        "attemptsAllowed": settings.otp_max_attempts, "sessionCreated": False,
        "note": "کلید واقعی پیامک تنظیم نشده است؛ کد فقط برای آزمون محلی برگردانده می‌شود." if not sms_configured else "ارسال پیامک در این نسخه آزمون نشده است.",
    }
    if not sms_configured and settings.dev_otp_echo and settings.env != "production":
        payload["devCode"] = issued["code"]
    _audit(db, request, None, "auth.otp_requested", "otp", body.mobile)
    db.commit()
    return payload


@router.post("/auth/otp/verify")
def otp_verify(body: OtpVerifyBody, request: Request, db: Session = Depends(get_db)):
    settings = get_settings(request)
    ok, code = request.app.state.otp_store.verify(body.mobile, body.code, settings.otp_max_attempts)
    if not ok:
        status = 401 if code in ("OTP_INVALID", "OTP_ALREADY_USED") else 400
        raise HTTPException(status_code=status, detail={"code": code, "message": "کد یک‌بارمصرف معتبر نیست."})
    user = db.query(User).filter(User.mobile == body.mobile).first()
    if not user:
        user = User(mobile=body.mobile, role_key="customer", status="active", auth_provider="otp")
        db.add(user)
        db.flush()
    if user.status == "suspended":
        raise HTTPException(status_code=403, detail={"code": "ACCOUNT_SUSPENDED", "message": "این حساب غیرفعال است."})
    _audit(db, request, user, "auth.otp_verified", "user", user.id)
    db.commit()
    return {"ok": True, "user": _user_public(user), "token": create_access_token(user, settings), "tokenType": "bearer", "sessionCreated": True}


@router.post("/auth/google")
def google_login(body: GoogleBody, request: Request, db: Session = Depends(get_db)):
    settings = get_settings(request)
    toggles = _get_toggles(request, db)
    if not toggles["google"] or not (settings.key_present("google_client_id") and settings.key_present("google_client_secret")):
        raise HTTPException(status_code=503, detail={"code": "NEEDS_GOOGLE_OAUTH_CONFIG", "missingKeys": ["google"], "message": "ورود گوگل تا تنظیم کلیدهای OAuth غیرفعال است."})
    try:
        import jwt as pyjwt
        from jwt import PyJWKClient

        jwk_client = PyJWKClient("https://www.googleapis.com/oauth2/v3/certs")
        signing_key = jwk_client.get_signing_key_from_jwt(body.id_token)
        claims = pyjwt.decode(body.id_token, signing_key.key, algorithms=["RS256"], audience=settings.keys["google_client_id"])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=401, detail={"code": "INVALID_GOOGLE_TOKEN", "message": "توکن گوگل معتبر نیست."}) from exc
    email = claims.get("email")
    if not email or not claims.get("email_verified"):
        raise HTTPException(status_code=401, detail={"code": "GOOGLE_EMAIL_UNVERIFIED", "message": "ایمیل گوگل تأیید نشده است."})
    user = db.query(User).filter(User.email == email).first()
    if not user:
        user = User(email=email, full_name=claims.get("name"), role_key="customer", status="active", auth_provider="google")
        db.add(user)
        db.flush()
    _audit(db, request, user, "auth.google_login", "user", user.id)
    db.commit()
    return {"ok": True, "user": _user_public(user), "token": create_access_token(user, settings), "tokenType": "bearer"}


@router.post("/auth/password-reset/request")
def password_reset_request(body: PasswordResetBody, request: Request, db: Session = Depends(get_db)):
    settings = get_settings(request)
    allowed, retry = request.app.state.limiter.hit(f"reset:{body.email.lower()}", 3, 900)
    if not allowed:
        raise HTTPException(status_code=429, detail={"code": "RATE_LIMITED", "retryAfter": retry, "message": "درخواست بازیابی بیش از حد مجاز است."}, headers={"Retry-After": str(retry)})
    user = db.query(User).filter(User.email == body.email).first()
    request_id = f"RST-{secrets.token_hex(6)}"
    _audit(db, request, user, "auth.password_reset_requested", "user", user.id if user else None, {"requestId": request_id, "emailSent": False})
    db.commit()
    return {
        "ok": True, "requestId": request_id, "emailSent": False, "emailConfigured": settings.key_present("smtp"),
        "sender": settings.email_from, "message": "اگر این ایمیل ثبت شده باشد، درخواست بازیابی ثبت می‌شود. ارسال ایمیل واقعی نیازمند تنظیم SMTP است.",
    }


@router.post("/auth/invite/accept", status_code=201)
def accept_invite(body: InviteAcceptBody, request: Request, db: Session = Depends(get_db)):
    from ..security import sha256_hex

    token_hash = sha256_hex(body.token)
    invite = db.query(Invite).filter(Invite.token_hash == token_hash).first()
    now = utcnow()
    if not invite or invite.accepted_at is not None:
        raise HTTPException(status_code=404, detail={"code": "INVITE_NOT_FOUND", "message": "دعوت‌نامه معتبر نیست."})
    expires = invite.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=now.tzinfo)
    if expires < now:
        raise HTTPException(status_code=410, detail={"code": "INVITE_EXPIRED", "message": "دعوت‌نامه منقضی شده است."})
    if db.query(User).filter(User.email == invite.email).first():
        raise HTTPException(status_code=409, detail={"code": "EMAIL_EXISTS", "message": "این ایمیل قبلاً ثبت شده است."})
    user = User(
        email=invite.email, password_hash=hash_password(body.password), full_name=body.full_name,
        role_key=invite.role_key, status="active", auth_provider="invite",
    )
    db.add(user)
    invite.accepted_at = now
    db.flush()
    _audit(db, request, user, "auth.invite_accepted", "invite", invite.id, {"role": invite.role_key})
    db.commit()
    return {"ok": True, "user": _user_public(user), "token": create_access_token(user, get_settings(request)), "tokenType": "bearer"}


@router.get("/auth/me")
def me(request: Request, user: User = Depends(get_optional_user), db: Session = Depends(get_db)):
    if user is None:
        return {"authenticated": False, "user": None, "authModes": _get_toggles(request, db)}
    return {"authenticated": True, "user": _user_public(user), "authModes": _get_toggles(request, db)}


# ---------------- admin: RBAC, invites, approvals, audit, auth toggles ----------------

@router.get("/admin/roles")
def list_roles(user: User = Depends(require_permission("roles:view"))):
    return {
        "ok": True, "totalRoles": len(ALL_ROLES), "families": ROLE_FAMILIES,
        "actions": list(ALL_ACTIONS), "guestPermissions": sorted(GUEST_PERMISSIONS),
        "roles": serializable_roles(),
    }


@router.get("/admin/roles/{role_key}")
def get_role(role_key: str, user: User = Depends(require_permission("roles:view"))):
    if not is_known_role(role_key):
        raise HTTPException(status_code=404, detail={"code": "ROLE_NOT_FOUND", "message": "نقش پیدا نشد."})
    meta = dict(ROLE_META[role_key])
    if role_key == "customer":
        meta["checkout"] = False
        meta["note"] = "برای «مشتری حقیقی» تا زمان فعال شدن فروش اینترنتی، فقط کاتالوگ، علاقه‌مندی، پروفایل، پشتیبانی و پروتز مجازی خصوصی فعال است؛ بدون قیمت همکاری و بدون پرداخت آنلاین."
    return {"ok": True, "role": meta}


@router.get("/admin/auth-modes")
def get_auth_modes(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("settings:view"))):
    settings = get_settings(request)
    return {"ok": True, "toggles": _get_toggles(request, db), "available": {"standalone": True, "otp": settings.key_present("sms"), "google": settings.key_present("google_client_id") and settings.key_present("google_client_secret")}}


@router.patch("/admin/auth-toggles")
def set_auth_toggles(body: TogglesBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("settings:edit"))):
    settings = get_settings(request)
    toggles = _get_toggles(request, db)
    if body.google is True and not (settings.key_present("google_client_id") and settings.key_present("google_client_secret")):
        raise HTTPException(status_code=409, detail={"code": "NEEDS_GOOGLE_OAUTH_CONFIG", "message": "کلیدهای OAuth گوگل تنظیم نشده‌اند."})
    if body.otp is True and settings.env == "production" and not settings.key_present("sms"):
        raise HTTPException(status_code=409, detail={"code": "NEEDS_SMS_KEY", "message": "برای فعال‌سازی ورود پیامکی در محیط عملیاتی، کلید پیامک لازم است."})
    for field in ("standalone", "otp", "google"):
        val = getattr(body, field)
        if val is not None:
            toggles[field] = bool(val)
    row = db.get(PlatformSetting, "auth_toggles")
    if row:
        row.value = dict(toggles)
        row.updated_at = utcnow()
    else:
        db.add(PlatformSetting(key="auth_toggles", value=dict(toggles)))
    _audit(db, request, user, "settings.auth_toggles_updated", "settings", "auth_toggles", toggles)
    db.commit()
    return {"ok": True, "toggles": toggles}


@router.post("/admin/users", status_code=201)
def create_user(body: CreateUserBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("users:create"))):
    if not is_known_role(body.role_key):
        raise HTTPException(status_code=422, detail={"code": "UNKNOWN_ROLE", "message": "نقش ناشناخته است."})
    if body.status not in ("active", "pending_review", "suspended"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_STATUS"})
    if db.query(User).filter(User.email == body.email).first():
        raise HTTPException(status_code=409, detail={"code": "EMAIL_EXISTS"})
    new_user = User(email=body.email, password_hash=hash_password(body.password), full_name=body.full_name, role_key=body.role_key, status=body.status, auth_provider="invite")
    db.add(new_user)
    db.flush()
    _audit(db, request, user, "users.created", "user", new_user.id, {"role": body.role_key})
    db.commit()
    return {"ok": True, "user": _user_public(new_user)}


@router.get("/admin/users")
def list_users(db: Session = Depends(get_db), user: User = Depends(require_permission("users:view"))):
    rows = db.query(User).order_by(User.id.asc()).all()
    return {"ok": True, "users": [_user_public(u) for u in rows]}


@router.patch("/admin/users/{user_id}")
def update_user(user_id: int, body: RoleUpdateBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("users:edit"))):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail={"code": "USER_NOT_FOUND"})
    if body.role_key is not None:
        if not is_known_role(body.role_key):
            raise HTTPException(status_code=422, detail={"code": "UNKNOWN_ROLE"})
        target.role_key = body.role_key
    if body.status is not None:
        if body.status not in ("active", "pending_review", "suspended"):
            raise HTTPException(status_code=422, detail={"code": "INVALID_STATUS"})
        target.status = body.status
    _audit(db, request, user, "users.updated", "user", target.id, body.model_dump(exclude_none=True))
    db.commit()
    return {"ok": True, "user": _user_public(target)}


@router.post("/admin/invites", status_code=201)
def create_invite(body: InviteBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("users:create"))):
    if not is_known_role(body.role_key):
        raise HTTPException(status_code=422, detail={"code": "UNKNOWN_ROLE"})
    raw_token = secrets.token_urlsafe(32)
    from ..security import sha256_hex

    invite = Invite(
        email=body.email, role_key=body.role_key, token_hash=sha256_hex(raw_token), invited_by=user.id,
        expires_at=utcnow() + timedelta(hours=body.expires_hours),
    )
    db.add(invite)
    db.flush()
    _audit(db, request, user, "invites.created", "invite", invite.id, {"email": body.email, "role": body.role_key})
    db.commit()
    return {"ok": True, "inviteId": invite.id, "token": raw_token, "expiresAt": invite.expires_at.isoformat(), "role": body.role_key, "emailSent": False}


@router.get("/admin/invites")
def list_invites(db: Session = Depends(get_db), user: User = Depends(require_permission("users:view"))):
    rows = db.query(Invite).order_by(Invite.id.desc()).all()
    return {"ok": True, "invites": [
        {"id": i.id, "email": i.email, "role": i.role_key, "expiresAt": i.expires_at.isoformat(), "acceptedAt": i.accepted_at.isoformat() if i.accepted_at else None}
        for i in rows
    ]}


def _apply_approval_effect(db: Session, req: ApprovalRequest, actor: User):
    if req.kind == "wholesale_price_access":
        target_id = req.payload.get("user_id")
        target = db.get(User, target_id) if target_id else None
        if not target:
            raise HTTPException(status_code=422, detail={"code": "TARGET_USER_NOT_FOUND"})
        target.role_key = "wholesale_partner"
        target.status = "active"
        return {"applied": "wholesale_price_access", "userId": target.id, "role": "wholesale_partner"}
    return {"applied": "recorded_only", "kind": req.kind}


@router.post("/admin/approvals", status_code=201)
def create_approval(body: ApprovalCreateBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("approvals:create"))):
    if len(body.steps) < 2:
        raise HTTPException(status_code=422, detail={"code": "MULTI_STEP_REQUIRED", "message": "درخواست تأیید باید دست‌کم دو مرحله داشته باشد."})
    for role in body.steps:
        if not is_known_role(role):
            raise HTTPException(status_code=422, detail={"code": "UNKNOWN_STEP_ROLE", "role": role})
    steps = [{"role": r, "decided_by": None, "decided_at": None, "decision": None, "note": None} for r in body.steps]
    req = ApprovalRequest(kind=body.kind, payload=body.payload, requester_id=user.id, status="pending", current_step=0, steps=steps)
    db.add(req)
    db.flush()
    _audit(db, request, user, "approvals.created", "approval", req.id, {"kind": req.kind, "steps": body.steps})
    db.commit()
    return {"ok": True, "approval": _approval_public(req)}


def _approval_public(req: ApprovalRequest) -> dict:
    return {
        "id": req.id, "kind": req.kind, "payload": req.payload, "status": req.status, "currentStep": req.current_step,
        "steps": req.steps, "requesterId": req.requester_id, "createdAt": req.created_at.isoformat(),
        "decidedAt": req.decided_at.isoformat() if req.decided_at else None,
    }


@router.get("/admin/approvals")
def list_approvals(db: Session = Depends(get_db), user: User = Depends(require_permission("approvals:view"))):
    rows = db.query(ApprovalRequest).order_by(ApprovalRequest.id.desc()).all()
    return {"ok": True, "approvals": [_approval_public(r) for r in rows]}


@router.get("/admin/approvals/{approval_id}")
def get_approval(approval_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission("approvals:view"))):
    req = db.get(ApprovalRequest, approval_id)
    if not req:
        raise HTTPException(status_code=404, detail={"code": "APPROVAL_NOT_FOUND"})
    return {"ok": True, "approval": _approval_public(req)}


@router.post("/admin/approvals/{approval_id}/decide")
def decide_approval(approval_id: int, body: ApprovalDecisionBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("approvals:approve"))):
    req = db.get(ApprovalRequest, approval_id)
    if not req:
        raise HTTPException(status_code=404, detail={"code": "APPROVAL_NOT_FOUND"})
    if req.status != "pending":
        raise HTTPException(status_code=409, detail={"code": "APPROVAL_ALREADY_DECIDED", "status": req.status})
    if body.decision not in ("approve", "reject"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_DECISION"})
    if req.requester_id == user.id:
        raise HTTPException(status_code=403, detail={"code": "SELF_APPROVAL_FORBIDDEN", "message": "درخواست‌کننده نمی‌تواند درخواست خود را تأیید کند."})
    step_index = req.current_step
    steps = [dict(s) for s in (req.steps or [])]
    if step_index >= len(steps):
        raise HTTPException(status_code=409, detail={"code": "NO_PENDING_STEP"})
    step = steps[step_index]
    if user.role_key != step["role"]:
        raise HTTPException(status_code=403, detail={"code": "STEP_ROLE_MISMATCH", "requiredRole": step["role"], "message": "این مرحله نیازمند نقش دیگری است."})
    now = utcnow()
    step.update({"decided_by": user.id, "decided_at": now.isoformat(), "decision": body.decision, "note": body.note})
    steps[step_index] = step
    req.steps = steps
    effect = None
    if body.decision == "reject":
        req.status = "rejected"
        req.decided_at = now
    else:
        req.current_step = step_index + 1
        if req.current_step >= len(steps):
            req.status = "approved"
            req.decided_at = now
            effect = _apply_approval_effect(db, req, user)
    _audit(db, request, user, f"approvals.{body.decision}", "approval", req.id, {"step": step_index, "status": req.status, "effect": effect})
    db.commit()
    result = {"ok": True, "approval": _approval_public(req)}
    if effect:
        result["effect"] = effect
    return result


@router.get("/admin/audit")
def audit_list(request: Request, limit: int = 100, offset: int = 0, db: Session = Depends(get_db), user: User = Depends(require_permission("audit:view"))):
    limit = max(1, min(500, limit))
    total = db.query(func.count(AuditLog.id)).scalar() or 0
    rows = db.query(AuditLog).order_by(AuditLog.id.desc()).offset(max(0, offset)).limit(limit).all()
    return {
        "ok": True, "total": total, "immutable": True,
        "entries": [
            {"id": r.id, "ts": r.ts.isoformat(), "actorId": r.actor_id, "actorRole": r.actor_role, "action": r.action,
             "resource": r.resource, "resourceId": r.resource_id, "details": r.details, "ip": r.ip,
             "prevHash": r.prev_hash, "entryHash": r.entry_hash}
            for r in rows
        ],
    }


@router.get("/admin/audit/verify")
def audit_verify(db: Session = Depends(get_db), user: User = Depends(require_permission("audit:view"))):
    return {"ok": True, **verify_audit_chain(db)}


@router.get("/admin/audit/export")
def audit_export(db: Session = Depends(get_db), user: User = Depends(require_permission("audit:export"))):
    rows = db.query(AuditLog).order_by(AuditLog.id.asc()).all()
    return {"ok": True, "format": "json", "entries": [
        {"id": r.id, "ts": r.ts.isoformat(), "actorId": r.actor_id, "actorRole": r.actor_role, "action": r.action,
         "resource": r.resource, "resourceId": r.resource_id, "details": r.details, "entryHash": r.entry_hash}
        for r in rows
    ], "chain": verify_audit_chain(db)}


@router.get("/admin/rbac/me")
def my_permissions(user: User | None = Depends(get_optional_user)):  # type: ignore[assignment]
    if user is None:
        return {"authenticated": False, "role": "guest", "family": None, "permissions": sorted(GUEST_PERMISSIONS)}
    from ..rbac import ROLE_FAMILY

    return {"authenticated": True, "role": user.role_key, "family": ROLE_FAMILY.get(user.role_key), "permissions": sorted(role_permissions(user.role_key)), "status": user.status}
