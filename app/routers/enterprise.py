"""Private enterprise tier: geo/BI, hard financial gate, API key/quota/circuit gateway, backups, health."""
from __future__ import annotations

import secrets
import time
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session, selectinload

from .. import __version__
from ..backup import BackupError, create_backup, list_backups, verify_restore
from ..deps import get_db, get_settings, require_permission
from ..models import ApiKey, InventoryMovement, Order, PartnerNode, PlatformSetting, TryOnAsset, User, utcnow
from ..modules import module_descriptors
from ..rbac import can_view_financial_analytics, has_permission, roles_with_permission
from ..security import sha256_hex
from ..services import add_audit, haversine_km, node_covers

router = APIRouter(prefix="/api/v1", tags=["enterprise"])


def gateway_downstream(payload: dict) -> dict:
    """Default local loopback target. A real upstream adapter must be configured before production use."""
    return {"upstream": "local-loopback", "echo": payload}


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


# ---------------- health & module status ----------------

@router.get("/health")
def health(request: Request, db: Session = Depends(get_db)):
    settings = get_settings(request)
    db_ok = True
    try:
        db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        db_ok = False
    return {
        "ok": db_ok, "service": "aghighgold-platform", "version": __version__, "env": settings.env,
        "database": {"ok": db_ok, "scheme": settings.database_url.split(":", 1)[0]},
        "featureFlags": settings.feature_flags,
        "integrations": settings.integration_status(),
        "missingKeys": settings.missing_keys(),
        "modules": module_descriptors(settings),
    }


@router.get("/modules/status")
def modules_status(request: Request):
    return {"ok": True, "modules": module_descriptors(get_settings(request))}


@router.get("/enterprise/settings")
def platform_settings(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("settings:view"))):
    settings = get_settings(request)
    auth_row = db.get(PlatformSetting, "auth_toggles")
    return {
        "ok": True, "env": settings.env, "featureFlags": settings.feature_flags,
        "integrationStatus": settings.integration_status(), "authToggles": auth_row.value if auth_row else None,
        "goldFixture": settings.gold_fixture, "retentionHours": settings.vto_retention_hours,
    }


# ---------------- Iran smart map / geo ----------------

class NodeBody(BaseModel):
    kind: str
    name: str = Field(min_length=2, max_length=255)
    province: str = Field(min_length=2, max_length=128)
    city: str = Field(min_length=2, max_length=128)
    district: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    service_radius_km: float | None = Field(default=None, gt=0, le=1000)
    owner_user_id: int | None = None
    source: str = "unverified"


@router.post("/enterprise/geo/nodes", status_code=201)
def create_node(body: NodeBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("geo:create"))):
    if body.kind not in ("agent", "wholesaler", "retailer"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_NODE_KIND"})
    node = PartnerNode(**body.model_dump(), created_at=utcnow())
    db.add(node)
    db.flush()
    add_audit(db, actor=user, action="geo.node_created", resource="partner_node", resource_id=node.id, details={"kind": body.kind, "province": body.province, "city": body.city, "source": body.source}, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "node": _node_public(node)}


def _node_public(n: PartnerNode) -> dict:
    return {
        "id": n.id, "kind": n.kind, "name": n.name, "province": n.province, "city": n.city, "district": n.district,
        "latitude": n.latitude, "longitude": n.longitude, "serviceRadiusKm": n.service_radius_km,
        "hasLocation": n.latitude is not None and n.longitude is not None,
        "source": n.source, "ownerUserId": n.owner_user_id,
    }


@router.get("/enterprise/geo/nodes")
def list_nodes(kind: str | None = None, province: str | None = None, db: Session = Depends(get_db), user: User = Depends(require_permission("geo:view"))):
    q = db.query(PartnerNode)
    if kind:
        q = q.filter(PartnerNode.kind == kind)
    if province:
        q = q.filter(PartnerNode.province == province)
    rows = q.order_by(PartnerNode.id.asc()).all()
    return {"ok": True, "nodes": [_node_public(n) for n in rows], "storage": "lat_lon_sqlalchemy_postgis_ready"}


@router.get("/enterprise/geo/summary")
def geo_summary(db: Session = Depends(get_db), user: User = Depends(require_permission("geo:view"))):
    rows = db.query(PartnerNode).all()
    by_kind: dict[str, int] = defaultdict(int)
    by_province: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    by_city: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    by_district: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    missing_location = []
    for n in rows:
        by_kind[n.kind] += 1
        by_province[n.province][n.kind] += 1
        by_city[n.city][n.kind] += 1
        if n.district:
            by_district[n.district][n.kind] += 1
        if n.latitude is None or n.longitude is None:
            missing_location.append(n.id)
    return {
        "ok": True, "totalNodes": len(rows), "byKind": dict(by_kind),
        "byProvince": {k: dict(v) for k, v in by_province.items()},
        "byCity": {k: dict(v) for k, v in by_city.items()},
        "byDistrict": {k: dict(v) for k, v in by_district.items()},
        "nodesMissingCoordinates": missing_location,
        "note": "No coordinates are invented; nodes without verified lat/lon stay unmapped until the owner provides coordinates.",
    }


@router.get("/enterprise/geo/coverage-gaps")
def coverage_gaps(db: Session = Depends(get_db), user: User = Depends(require_permission("geo:view"))):
    nodes = db.query(PartnerNode).all()
    orders = db.query(Order).all()
    node_cities = {n.city for n in nodes if n.city}
    node_provinces = {n.province for n in nodes if n.province}
    order_cities = {o.city for o in orders if o.city}
    order_provinces = {o.province for o in orders if o.province}
    gaps = {
        "dataAvailable": bool(orders),
        "source": "orders_plus_partner_nodes",
        "citiesWithoutNode": sorted(c for c in order_cities if c not in node_cities),
        "provincesWithoutNode": sorted(p for p in order_provinces if p not in node_provinces),
        "nodesMissingCoordinates": [n.id for n in nodes if n.latitude is None or n.longitude is None],
        "nodesMissingServiceRadius": [n.id for n in nodes if not n.service_radius_km],
        "ordersCount": len(orders),
        "note": "If there is no order history, coverage cannot be inferred beyond registered nodes.",
    }
    if not orders:
        gaps["reason"] = "NO_ORDER_HISTORY"
    return {"ok": True, **gaps}


class CoverageCheckBody(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    kind: str | None = None


@router.post("/enterprise/geo/coverage-check")
def coverage_check(body: CoverageCheckBody, db: Session = Depends(get_db), user: User = Depends(require_permission("geo:view"))):
    q = db.query(PartnerNode)
    if body.kind:
        q = q.filter(PartnerNode.kind == body.kind)
    covering = []
    nearest = None
    for n in q.all():
        if n.latitude is None or n.longitude is None:
            continue
        dist = haversine_km(body.latitude, body.longitude, n.latitude, n.longitude)
        if nearest is None or dist < nearest[0]:
            nearest = (dist, n)
        if n.service_radius_km and dist <= n.service_radius_km:
            covering.append({"nodeId": n.id, "name": n.name, "kind": n.kind, "distanceKm": round(dist, 2), "serviceRadiusKm": n.service_radius_km})
    return {
        "ok": True, "covered": bool(covering), "coveringNodes": covering,
        "nearestNode": {"nodeId": nearest[1].id, "distanceKm": round(nearest[0], 2)} if nearest else None,
        "method": "haversine", "postgisExecuted": False,
    }


# ---------------- BI analytics (hard gate on financial & weight) ----------------

def _orders(db: Session) -> list[Order]:
    return db.query(Order).options(selectinload(Order.items)).all()


def _require_financial(user: User):
    if not can_view_financial_analytics(user.role_key):
        raise HTTPException(status_code=403, detail={"code": "FINANCIAL_ANALYTICS_FORBIDDEN", "message": "تحلیل مالی و وزنی نیازمند مجوز صریح سازمانی است."})


@router.get("/enterprise/analytics/financial")
def financial_analytics(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("analytics_financial:view"))):
    _require_financial(user)
    orders = _orders(db)
    add_audit(db, actor=user, action="analytics.financial_viewed", resource="analytics", details={"orders": len(orders)}, ip=_client_ip(request))
    db.commit()
    if not orders:
        return {
            "ok": True, "dataAvailable": False, "reason": "NO_ORDER_HISTORY", "orderCount": 0,
            "totalValueIRT": 0, "totalWeightG": 0, "bySku": [], "accessRoles": roles_with_permission("analytics_financial:view"),
            "note": "No real order history exists; no numbers were invented.",
        }
    total_value = 0
    total_weight = 0.0
    by_sku: dict[int, dict] = {}
    for o in orders:
        total_value += o.total_irt or 0
        for it in o.items:
            w = (it.weight_g or 0) * it.quantity
            total_weight += w
            entry = by_sku.setdefault(it.product_id, {"productId": it.product_id, "quantity": 0, "weightG": 0.0, "valueIRT": 0})
            entry["quantity"] += it.quantity
            entry["weightG"] = round(entry["weightG"] + w, 3)
            entry["valueIRT"] += (it.unit_price_irt or 0) * it.quantity
    return {
        "ok": True, "dataAvailable": True, "orderCount": len(orders),
        "totalValueIRT": total_value, "totalWeightG": round(total_weight, 3),
        "bySku": sorted(by_sku.values(), key=lambda x: x["productId"]),
        "currency": "IRT", "weightUnit": "g", "gatedBy": "analytics_financial:view",
    }


@router.get("/enterprise/analytics/sales")
def sales_analytics(group_by: str = "sku", db: Session = Depends(get_db), user: User = Depends(require_permission("analytics_sales:view"))):
    if group_by not in ("sku", "province", "city"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_GROUP_BY"})
    orders = _orders(db)
    financial = can_view_financial_analytics(user.role_key) and has_permission(user.role_key, "analytics_financial:view")
    if not orders:
        return {"ok": True, "dataAvailable": False, "reason": "NO_ORDER_HISTORY", "groupBy": group_by, "groups": [], "orderCount": 0, "includesWeightAndValue": False}
    groups: dict[str, dict] = {}
    customers: dict[int, int] = defaultdict(int)
    for o in orders:
        if o.customer_id:
            customers[o.customer_id] += 1
        if group_by == "sku":
            for it in o.items:
                g = groups.setdefault(str(it.product_id), {"key": str(it.product_id), "orders": 0, "quantity": 0})
                g["orders"] += 1
                g["quantity"] += it.quantity
                if financial:
                    g["weightG"] = round(g.get("weightG", 0.0) + (it.weight_g or 0) * it.quantity, 3)
                    g["valueIRT"] = g.get("valueIRT", 0) + (it.unit_price_irt or 0) * it.quantity
        else:
            key = str(o.province if group_by == "province" else o.city or "unknown")
            g = groups.setdefault(key, {"key": key, "orders": 0, "quantity": 0})
            g["orders"] += 1
            g["quantity"] += sum(it.quantity for it in o.items)
            if financial:
                g["weightG"] = round(g.get("weightG", 0.0) + sum((it.weight_g or 0) * it.quantity for it in o.items), 3)
                g["valueIRT"] = g.get("valueIRT", 0) + (o.total_irt or 0)
    repeat_rate = round(sum(1 for c in customers.values() if c > 1) / len(customers), 4) if customers else None
    result = {
        "ok": True, "dataAvailable": True, "groupBy": group_by, "orderCount": len(orders),
        "groups": list(groups.values()), "repeatRate": repeat_rate,
        "includesWeightAndValue": financial,
    }
    if not financial:
        result["note"] = "Weight and value are omitted because your role has no financial analytics permission."
    return result


@router.get("/enterprise/analytics/scorecards")
def scorecards(db: Session = Depends(get_db), user: User = Depends(require_permission("analytics_sales:view"))):
    nodes = db.query(PartnerNode).all()
    orders = _orders(db)
    assigned: dict[int, dict] = {}
    for o in orders:
        for step in (o.route_chain or []):
            if step.get("status") == "assigned" and step.get("nodeId"):
                entry = assigned.setdefault(step["nodeId"], {"orders": 0, "quantity": 0})
                entry["orders"] += 1
                entry["quantity"] += sum(it.quantity for it in o.items)
    cards = []
    for n in nodes:
        data = assigned.get(n.id, {"orders": 0, "quantity": 0})
        cards.append({"nodeId": n.id, "name": n.name, "kind": n.kind, "province": n.province, "city": n.city, "orders": data["orders"], "quantity": data["quantity"], "ordersAssigned": data["orders"] > 0})
    return {"ok": True, "dataAvailable": bool(nodes or orders), "scorecards": cards}


@router.get("/enterprise/analytics/forecast")
def forecast(db: Session = Depends(get_db), user: User = Depends(require_permission("analytics_sales:view"))):
    orders = _orders(db)
    buckets: dict[str, int] = defaultdict(int)
    for o in orders:
        buckets[o.created_at.strftime("%Y-%m")] += 1
    periods = sorted(buckets.items())
    if len(periods) < 3:
        return {
            "ok": True, "status": "INSUFFICIENT_DATA", "periods": len(periods), "history": [{"period": k, "orders": v} for k, v in periods],
            "forecast": [], "method": None, "note": "Forecasting needs at least 3 periods of real order history; no value was invented.",
        }
    values = [v for _, v in periods]
    next_period = periods[-1][0]
    year, month = int(next_period[:4]), int(next_period[5:7])
    month += 1
    if month > 12:
        month = 1
        year += 1
    ma = round(sum(values[-3:]) / 3, 2)
    return {
        "ok": True, "status": "OK", "periods": len(periods), "history": [{"period": k, "orders": v} for k, v in periods],
        "forecast": [{"period": f"{year:04d}-{month:02d}", "orders": ma}], "method": "naive_3_period_moving_average",
        "note": "Heuristic baseline, not an ML demand model; replace with a validated model when real history exists.",
    }


# ---------------- central API key / quota / circuit-breaker gateway ----------------

class ApiKeyBody(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    quota_per_minute: int | None = Field(default=None, ge=1, le=100000)


def _key_public(k: ApiKey) -> dict:
    return {"id": k.id, "name": k.name, "prefix": k.prefix, "ownerId": k.owner_id, "quotaPerMinute": k.quota_per_minute, "enabled": k.enabled, "createdAt": k.created_at.isoformat(), "lastUsedAt": k.last_used_at.isoformat() if k.last_used_at else None}


@router.post("/enterprise/api-keys", status_code=201)
def create_api_key(body: ApiKeyBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("api_keys:create"))):
    settings = get_settings(request)
    prefix = secrets.token_hex(4)
    secret = secrets.token_urlsafe(24)
    raw = f"agk_{prefix}_{secret}"
    key = ApiKey(
        name=body.name, prefix=prefix, key_hash=sha256_hex(raw), owner_id=user.id,
        quota_per_minute=body.quota_per_minute or settings.gateway_quota_per_minute, enabled=True,
    )
    db.add(key)
    db.flush()
    add_audit(db, actor=user, action="api_keys.created", resource="api_key", resource_id=key.id, details={"prefix": prefix, "quotaPerMinute": key.quota_per_minute}, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "apiKey": raw, "key": _key_public(key), "note": "کلید فقط همین یک بار نمایش داده می‌شود؛ نسخه هش‌شده ذخیره شد."}


@router.get("/enterprise/api-keys")
def list_api_keys(db: Session = Depends(get_db), user: User = Depends(require_permission("api_keys:view"))):
    q = db.query(ApiKey)
    if not has_permission(user.role_key, "users:view"):
        q = q.filter(ApiKey.owner_id == user.id)
    return {"ok": True, "keys": [_key_public(k) for k in q.order_by(ApiKey.id.desc()).all()]}


class ApiKeyPatch(BaseModel):
    enabled: bool | None = None
    quota_per_minute: int | None = Field(default=None, ge=1, le=100000)


@router.patch("/enterprise/api-keys/{key_id}")
def patch_api_key(key_id: int, body: ApiKeyPatch, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("api_keys:edit"))):
    key = db.get(ApiKey, key_id)
    if not key:
        raise HTTPException(status_code=404, detail={"code": "API_KEY_NOT_FOUND"})
    if key.owner_id != user.id and not has_permission(user.role_key, "users:view"):
        raise HTTPException(status_code=404, detail={"code": "API_KEY_NOT_FOUND"})
    if body.enabled is not None:
        key.enabled = body.enabled
    if body.quota_per_minute is not None:
        key.quota_per_minute = body.quota_per_minute
    add_audit(db, actor=user, action="api_keys.updated", resource="api_key", resource_id=key.id, details=body.model_dump(exclude_none=True), ip=_client_ip(request))
    db.commit()
    return {"ok": True, "key": _key_public(key)}


class GatewayBody(BaseModel):
    payload: dict[str, Any] = {}


@router.post("/gateway/execute")
def gateway_execute(body: GatewayBody, request: Request, db: Session = Depends(get_db)):
    settings = get_settings(request)
    raw = request.headers.get("x-api-key") or ""
    if not raw:
        raise HTTPException(status_code=401, detail={"code": "API_KEY_REQUIRED", "message": "کلید API لازم است."})
    key = db.query(ApiKey).filter(ApiKey.key_hash == sha256_hex(raw)).first()
    if not key or not key.enabled:
        raise HTTPException(status_code=401, detail={"code": "API_KEY_INVALID"})
    breaker_key = f"apikey:{key.id}"
    breaker = request.app.state.breaker
    allowed, retry = breaker.allow(breaker_key)
    if not allowed:
        raise HTTPException(status_code=503, detail={"code": "CIRCUIT_OPEN", "retryAfter": retry, "message": "مدارشکن موقتاً باز است؛ کمی بعد دوباره تلاش کنید."}, headers={"Retry-After": str(retry)})
    ok_q, retry_q = request.app.state.limiter.hit(f"api-quota:{key.id}", key.quota_per_minute or settings.gateway_quota_per_minute, 60)
    if not ok_q:
        raise HTTPException(status_code=429, detail={"code": "QUOTA_EXCEEDED", "retryAfter": retry_q, "message": "سهمیه درخواست این کلید تمام شده است."}, headers={"Retry-After": str(retry_q)})
    try:
        result = gateway_downstream(body.payload)
    except Exception as exc:  # noqa: BLE001
        breaker.record_failure(breaker_key)
        add_audit(db, actor=None, action="gateway.downstream_failed", resource="api_key", resource_id=key.id, details={"error": str(exc)[:200]}, ip=_client_ip(request))
        db.commit()
        raise HTTPException(status_code=502, detail={"code": "DOWNSTREAM_ERROR", "message": "سرویس مقصد پاسخ نداد."}) from exc
    breaker.record_success(breaker_key)
    key.last_used_at = utcnow()
    add_audit(db, actor=None, action="gateway.call", resource="api_key", resource_id=key.id, details={"prefix": key.prefix}, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "result": result, "quotaPerMinute": key.quota_per_minute}


@router.get("/gateway/status")
def gateway_status(request: Request, key_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(require_permission("gateway:view"))):
    q = db.query(ApiKey)
    if key_id is not None:
        q = q.filter(ApiKey.id == key_id)
    keys = q.all()
    breaker = request.app.state.breaker
    return {"ok": True, "keys": [{"id": k.id, "prefix": k.prefix, "circuit": breaker.state(f"apikey:{k.id}")} for k in keys]}


# ---------------- backups & verified restore ----------------

@router.post("/enterprise/backups", status_code=201)
def backup_create(request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("backup:create"))):
    try:
        manifest = create_backup(db, get_settings(request), label=f"api:{user.role_key}")
    except BackupError as exc:
        raise HTTPException(status_code=503, detail={"code": exc.code, "message": exc.message}) from exc
    add_audit(db, actor=user, action="backup.created", resource="backup", resource_id=manifest["backupId"], details={"sha256": manifest["sha256"], "sizeBytes": manifest["sizeBytes"]}, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "backup": manifest}


@router.get("/enterprise/backups")
def backup_list(request: Request, user: User = Depends(require_permission("backup:view"))):
    return {"ok": True, "backups": list_backups(get_settings(request))}


@router.post("/enterprise/backups/{backup_id}/verify-restore")
def backup_verify_restore(backup_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("backup:restore"))):
    try:
        evidence = verify_restore(get_settings(request), backup_id)
    except BackupError as exc:
        raise HTTPException(status_code=404 if exc.code == "BACKUP_NOT_FOUND" else 422, detail={"code": exc.code, "message": exc.message}) from exc
    add_audit(db, actor=user, action="backup.restore_verified", resource="backup", resource_id=backup_id, details={"verified": evidence.get("verified"), "tablesChecked": evidence.get("tablesChecked")}, ip=_client_ip(request))
    db.commit()
    status = 200 if evidence.get("verified") else 409
    if status == 409:
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=409, content={"ok": False, "evidence": evidence})
    return {"ok": True, "evidence": evidence}
