"""FastAPI dependencies: DB session, current user, RBAC permission guard, feature flags."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .models import User
from .rbac import has_permission, role_permissions
from .security import decode_access_token


def get_settings(request: Request):
    return request.app.state.settings


def get_db(request: Request):
    db: Session = request.app.state.SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def get_optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    token = _bearer(request)
    if not token:
        return None
    payload = decode_access_token(token, request.app.state.settings)
    if not payload:
        return None
    try:
        user = db.get(User, int(payload["sub"]))
    except Exception:  # noqa: BLE001
        return None
    if not user or user.status == "suspended":
        return None
    return user


def get_current_user(user: User | None = Depends(get_optional_user)) -> User:
    if user is None:
        raise HTTPException(status_code=401, detail={"code": "AUTH_REQUIRED", "message": "ورود لازم است."})
    return user


def require_permission(permission: str):
    def dependency(user: User = Depends(get_current_user)) -> User:
        if permission not in role_permissions(user.role_key):
            raise HTTPException(
                status_code=403,
                detail={"code": "FORBIDDEN", "permission": permission, "message": "دسترسی لازم برای این عملیات وجود ندارد."},
            )
        return user

    return dependency


def require_any_permission(*permissions: str):
    def dependency(user: User = Depends(get_current_user)) -> User:
        perms = role_permissions(user.role_key)
        if not any(p in perms for p in permissions):
            raise HTTPException(
                status_code=403,
                detail={"code": "FORBIDDEN", "permissions": list(permissions), "message": "دسترسی لازم برای این عملیات وجود ندارد."},
            )
        return user

    return dependency


def require_feature(flag: str):
    def dependency(request: Request):
        settings = request.app.state.settings
        if not settings.feature_flags.get(flag, False):
            raise HTTPException(
                status_code=403,
                detail={"code": "NEEDS_ASSETS_OR_KEYS", "feature": flag, "state": "DISABLED_BY_FLAG", "message": "این ماژول تا زمان تأمین دارایی‌ها یا کلیدهای واقعی غیرفعال است."},
            )

    return dependency


def has_perm(user: User | None, permission: str) -> bool:
    return bool(user and permission in role_permissions(user.role_key))
