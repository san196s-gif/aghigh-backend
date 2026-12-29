"""Virtual try-on API: private per-user assets, manual delete, automatic 24-hour TTL, occlusion pipeline."""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..deps import get_db, get_settings, require_permission
from ..models import TryOnAsset, User, utcnow
from ..services import add_audit
from ..uploads import validate_image_for_vto
from ..vto_pipeline import CALIBRATION_STATUS, MESH_STATUS, OCCLUSION_MODE, RENDER_MODE, render_bangle_tryon, result_to_base64

router = APIRouter(prefix="/api/v1/vto", tags=["vto"])


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _asset_dir(settings, owner_id: int, asset_id: str) -> Path:
    return Path(settings.data_dir) / "tryon" / str(owner_id) / asset_id


def purge_expired(db: Session, settings, now: datetime | None = None) -> int:
    now = now or utcnow()
    rows = db.query(TryOnAsset).filter(TryOnAsset.deleted_at.is_(None)).all()
    removed = 0
    for row in rows:
        if _as_utc(row.expires_at) <= now:
            shutil.rmtree(_asset_dir(settings, row.owner_id, row.id), ignore_errors=True)
            row.deleted_at = now
            row.delete_reason = "ttl"
            removed += 1
    if removed:
        db.commit()
    return removed


def delete_asset_files(settings, row: TryOnAsset) -> None:
    shutil.rmtree(_asset_dir(settings, row.owner_id, row.id), ignore_errors=True)


def _public_asset(row: TryOnAsset, settings) -> dict:
    return {
        "id": row.id, "ownerId": row.owner_id, "sessionId": row.session_id, "mime": row.mime, "sizeBytes": row.size_bytes,
        "width": row.width, "height": row.height, "createdAt": _as_utc(row.created_at).isoformat(),
        "expiresAt": _as_utc(row.expires_at).isoformat(), "retentionHours": settings.vto_retention_hours,
        "private": True, "renderMode": row.render_mode or RENDER_MODE, "calibrationStatus": CALIBRATION_STATUS,
        "meshStatus": MESH_STATUS, "occlusionMode": OCCLUSION_MODE,
    }


@router.get("/policy")
def vto_policy(request: Request):
    settings = get_settings(request)
    return {
        "ok": True, "enabled": bool(settings.feature_flags.get("virtualTryOn")),
        "privatePerUser": True, "retentionHours": settings.vto_retention_hours, "autoDelete": True,
        "manualDelete": True, "publicExposure": False, "storageScope": "per-user-private-directory",
        "modes": ["photo-upload", "mobile-camera", "3d-human-reconstruction"],
        "jewelryTypes": ["bangles", "bracelets", "rings", "necklaces", "earrings"],
        "renderMode": RENDER_MODE, "calibrationStatus": CALIBRATION_STATUS, "meshStatus": MESH_STATUS,
        "occlusionMode": OCCLUSION_MODE, "computeLayer": "python-opencv-synthetic-fallback",
        "browserRenderer": "threejs-pbr-depth-pass (src/vto-lab)",
        "note": "خروجی سرور تا تأمین نقشه عمق و مش هر SKU با برچسب SYNTHETIC_FALLBACK/NEEDS_CALIBRATION_ASSETS ارائه می‌شود.",
    }


@router.post("/assets", status_code=201)
async def create_vto_asset(
    request: Request,
    file: UploadFile = File(...),
    params: str | None = Form(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission("vto:create")),
):
    settings = get_settings(request)
    if not settings.feature_flags.get("virtualTryOn"):
        raise HTTPException(status_code=403, detail={"code": "NEEDS_ASSETS_OR_KEYS", "feature": "virtualTryOn", "message": "ماژول پروتز مجازی غیرفعال است."})
    purge_expired(db, settings)
    data = await file.read(settings.max_upload_bytes + 1)
    check = validate_image_for_vto(file.filename or "", file.content_type, data, max_bytes=settings.max_upload_bytes)
    if not check["ok"]:
        raise HTTPException(status_code=422, detail={"code": check["code"], "message": check.get("message"), "stored": False})
    parsed: dict = {}
    if params:
        try:
            parsed = json.loads(params)
            if not isinstance(parsed, dict):
                raise ValueError
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail={"code": "INVALID_PARAMS", "message": "پارامترها باید JSON معتبر باشند."}) from exc
    result = render_bangle_tryon(data, parsed)
    if not result["ok"]:
        raise HTTPException(status_code=422, detail={"code": result["code"], "message": result.get("message")})
    asset_id = f"vto-{utcnow().strftime('%Y%m%d%H%M%S')}-{__import__('secrets').token_hex(6)}"
    now = utcnow()
    expires = now + timedelta(hours=settings.vto_retention_hours)
    directory = _asset_dir(settings, user.id, asset_id)
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "input.bin").write_bytes(data)
    (directory / "composite.png").write_bytes(result["compositePng"])
    (directory / "mask.png").write_bytes(result["maskPng"])
    session_id = request.headers.get("x-session-id")
    row = TryOnAsset(
        id=asset_id, owner_id=user.id, session_id=session_id, mime="image/png", size_bytes=len(result["compositePng"]),
        width=result["meta"]["imageWidth"], height=result["meta"]["imageHeight"],
        storage_key=f"{user.id}/{asset_id}/composite.png", kind="output", render_mode=result["meta"]["renderMode"],
        created_at=now, expires_at=expires,
    )
    db.add(row)
    add_audit(db, actor=user, action="vto.asset_created", resource="tryon_asset", resource_id=asset_id, details={"renderMode": result["meta"]["renderMode"], "occlusionMode": OCCLUSION_MODE, "retentionHours": settings.vto_retention_hours}, ip=request.client.host if request.client else None)
    db.commit()
    return {
        "ok": True, "asset": _public_asset(row, settings), "meta": result["meta"],
        **result_to_base64(result),
    }


@router.get("/assets")
def list_assets(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("vto:view"))):
    settings = get_settings(request)
    purge_expired(db, settings)
    rows = db.query(TryOnAsset).filter(TryOnAsset.owner_id == user.id, TryOnAsset.deleted_at.is_(None)).order_by(TryOnAsset.created_at.desc()).all()
    return {"ok": True, "assets": [_public_asset(r, settings) for r in rows]}


@router.get("/assets/{asset_id}")
def get_asset(asset_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("vto:view"))):
    settings = get_settings(request)
    purge_expired(db, settings)
    row = db.query(TryOnAsset).filter(TryOnAsset.id == asset_id, TryOnAsset.owner_id == user.id, TryOnAsset.deleted_at.is_(None)).first()
    if not row:
        # Never reveal whether another user's asset exists.
        raise HTTPException(status_code=404, detail={"code": "TRYON_ASSET_NOT_FOUND", "message": "تصویر پیدا نشد."})
    return {"ok": True, "asset": _public_asset(row, settings)}


@router.get("/assets/{asset_id}/image")
def get_asset_image(asset_id: str, request: Request, kind: str = Query(default="composite"), db: Session = Depends(get_db), user: User = Depends(require_permission("vto:view"))):
    settings = get_settings(request)
    purge_expired(db, settings)
    row = db.query(TryOnAsset).filter(TryOnAsset.id == asset_id, TryOnAsset.owner_id == user.id, TryOnAsset.deleted_at.is_(None)).first()
    if not row:
        raise HTTPException(status_code=404, detail={"code": "TRYON_ASSET_NOT_FOUND"})
    if kind not in ("composite", "mask", "input"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_KIND"})
    filename = {"composite": "composite.png", "mask": "mask.png", "input": "input.bin"}[kind]
    path = _asset_dir(settings, row.owner_id, row.id) / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail={"code": "TRYON_FILE_NOT_FOUND"})
    media = "image/png" if filename.endswith(".png") else (row.mime or "application/octet-stream")
    return FileResponse(path, media_type=media, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.delete("/assets/{asset_id}")
def delete_asset(asset_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("vto:delete"))):
    settings = get_settings(request)
    purge_expired(db, settings)
    row = db.query(TryOnAsset).filter(TryOnAsset.id == asset_id, TryOnAsset.owner_id == user.id, TryOnAsset.deleted_at.is_(None)).first()
    if not row:
        raise HTTPException(status_code=404, detail={"code": "TRYON_ASSET_NOT_FOUND"})
    delete_asset_files(settings, row)
    row.deleted_at = utcnow()
    row.delete_reason = "manual"
    add_audit(db, actor=user, action="vto.asset_deleted", resource="tryon_asset", resource_id=asset_id, details={"reason": "manual"}, ip=request.client.host if request.client else None)
    db.commit()
    return {"ok": True, "deleted": asset_id, "manual": True}


@router.post("/purge")
def purge(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("settings:edit"))):
    settings = get_settings(request)
    removed = purge_expired(db, settings)
    add_audit(db, actor=user, action="vto.ttl_purge", resource="tryon_asset", details={"removed": removed}, ip=request.client.host if request.client else None)
    db.commit()
    return {"ok": True, "removed": removed, "retentionHours": settings.vto_retention_hours}
