"""Shared services: immutable audit chain, catalog loader, geo helpers, routing, inventory ledger."""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from sqlalchemy import event, func
from sqlalchemy.orm import Session

from .models import AuditLog, InventoryMovement, Order, PartnerNode

DATA_DIR = Path(__file__).resolve().parent / "data"
POPULATED_COLLECTIONS = {"aghigh", "aghigh-plus", "aghigh-extra"}
HIDDEN_COLLECTIONS = {
    "royal", "aghigh-royal", "aghigh-special", "aghigh-classic", "aghigh-modern", "aghigh-traditional",
    "aghigh-wedding", "aghigh-kids", "aghigh-men", "aghigh-sets", "aghigh-necklaces", "aghigh-rings", "aghigh-earrings",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------- immutable audit chain ----------

def _canonical(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))


def audit_hash(prev_hash: str, entry: dict) -> str:
    return hashlib.sha256((prev_hash + "|" + _canonical(entry)).encode("utf-8")).hexdigest()


def _ts_key(dt: datetime | None) -> str | None:
    """Timezone-stable timestamp key so SQLite (naive) and Postgres (aware) hash identically."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.isoformat(timespec="microseconds")


def add_audit(db: Session, *, actor, action: str, resource: str, resource_id=None, details: dict | None = None, ip: str | None = None) -> AuditLog:
    prev = db.query(AuditLog).order_by(AuditLog.id.desc()).first()
    prev_hash = prev.entry_hash if prev else "GENESIS"
    ts = utcnow()
    actor_id = getattr(actor, "id", actor if isinstance(actor, int) else None)
    actor_role = getattr(actor, "role_key", None)
    body = {
        "ts": _ts_key(ts),
        "actor_id": actor_id,
        "actor_role": actor_role,
        "action": action,
        "resource": resource,
        "resource_id": str(resource_id) if resource_id is not None else None,
        "details": details or {},
        "ip": ip,
    }
    entry_hash = audit_hash(prev_hash, body)
    row = AuditLog(
        ts=ts, actor_id=actor_id, actor_role=actor_role, action=action, resource=resource,
        resource_id=body["resource_id"], details=body["details"], ip=ip, prev_hash=prev_hash, entry_hash=entry_hash,
    )
    db.add(row)
    db.flush()
    return row


def verify_audit_chain(db: Session) -> dict:
    rows = db.query(AuditLog).order_by(AuditLog.id.asc()).all()
    prev_hash = "GENESIS"
    for row in rows:
        body = {
            "ts": _ts_key(row.ts),
            "actor_id": row.actor_id,
            "actor_role": row.actor_role,
            "action": row.action,
            "resource": row.resource,
            "resource_id": row.resource_id,
            "details": row.details or {},
            "ip": row.ip,
        }
        expected = audit_hash(prev_hash, body)
        if row.prev_hash != prev_hash or row.entry_hash != expected:
            return {"valid": False, "brokenAt": row.id, "checked": len(rows)}
        prev_hash = row.entry_hash
    return {"valid": True, "checked": len(rows), "head": prev_hash}


def _forbid_mutation(*_args, **_kwargs):
    raise ValueError("AuditLog is append-only and immutable")


event.listen(AuditLog, "before_update", _forbid_mutation)
event.listen(AuditLog, "before_delete", _forbid_mutation)


# ---------- catalog ----------

@lru_cache(maxsize=1)
def load_products() -> list[dict]:
    path = DATA_DIR / "products.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else []


PRODUCT_FILES = (
    DATA_DIR / "products.json",
    Path(__file__).resolve().parents[2] / "src" / "data" / "products.json",
)


def clear_products_cache() -> None:
    load_products.cache_clear()


def write_products(products: list) -> list:
    """Persist product catalog to backend and storefront JSON files (developer-only)."""
    if not isinstance(products, list):
        raise ValueError("products must be a list")
    text = json.dumps(products, ensure_ascii=False, indent=2) + "\n"
    for path in PRODUCT_FILES:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    clear_products_cache()
    return products


@lru_cache(maxsize=1)
def load_meshes() -> dict:
    path = DATA_DIR / "3d-meshes.json"
    if not path.exists():
        return {"products": []}
    return json.loads(path.read_text(encoding="utf-8"))


def find_product(product_id_or_slug) -> dict | None:
    key = str(product_id_or_slug)
    for p in load_products():
        if str(p.get("id")) == key or str(p.get("slug")) == key or str(p.get("permalink", "")).strip("/").endswith(key):
            return p
    return None


def product_missing_fields(p: dict) -> dict:
    attrs = p.get("attrs") or []
    attr_names = {a.get("name") for a in attrs}
    missing_color = not (p.get("color") or "رنگ" in attr_names)
    missing_purity = not p.get("purity")
    missing_size = not ("سایز" in str(p.get("name", "")) or "انتخاب سایز" in attr_names or p.get("size"))
    return {"color": missing_color, "purity": missing_purity, "size": missing_size}


def public_product(p: dict) -> dict:
    """Guest-safe projection: no price keys of any kind (retail or wholesale)."""
    attrs = p.get("attrs") or []
    colors = [p.get("color")] if p.get("color") else []
    sizes = []
    for a in attrs:
        if a.get("name") == "رنگ":
            colors += [t.get("name") for t in (a.get("terms") or []) if t.get("name")]
        if a.get("name") == "انتخاب سایز":
            sizes += [t.get("name") for t in (a.get("terms") or []) if t.get("name")]
    missing = product_missing_fields(p)
    return {
        "id": p.get("id"),
        "slug": p.get("slug"),
        "name": p.get("name"),
        "code": p.get("code"),
        "weightG": p.get("weightG"),
        "collection": p.get("collection"),
        "image": p.get("image"),
        "gallery": p.get("gallery") or [],
        "short": p.get("short"),
        "permalink": p.get("permalink"),
        "purity": p.get("purity"),
        "colors": list(dict.fromkeys(colors)),
        "sizes": list(dict.fromkeys(sizes)),
        "missingFields": missing,
        "hasDataIssue": any(missing.values()),
        "priceVisibility": "login_required",
    }


def is_collection_public(slug: str | None) -> bool:
    if not slug:
        return False
    if slug in HIDDEN_COLLECTIONS:
        return False
    return slug in POPULATED_COLLECTIONS


def build_facets(products: list[dict]) -> dict:
    colors: dict[str, int] = {}
    sizes: dict[str, int] = {}
    for p in products:
        for c in public_product(p)["colors"]:
            colors[c] = colors.get(c, 0) + 1
        for s in public_product(p)["sizes"]:
            sizes[s] = sizes.get(s, 0) + 1
    return {
        "color": [{"value": k, "count": v} for k, v in sorted(colors.items())],
        "size": [{"value": k, "count": v} for k, v in sorted(sizes.items())],
    }


# ---------- geo ----------

def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def node_covers(node: PartnerNode, lat: float, lon: float) -> bool:
    if node.latitude is None or node.longitude is None or not node.service_radius_km:
        return False
    return haversine_km(node.latitude, node.longitude, lat, lon) <= node.service_radius_km


# ---------- order routing ----------

def build_route_chain(db: Session, order: Order) -> list[dict]:
    """Customer -> Agent -> Wholesaler -> Factory Sales Manager. No person is invented when no node matches."""
    chain: list[dict] = [
        {"stage": "customer", "status": "completed", "ref": order.customer_id or order.created_by},
    ]
    for stage, kind in (("agent", "agent"), ("wholesaler", "wholesaler")):
        candidates = (
            db.query(PartnerNode)
            .filter(PartnerNode.kind == kind)
            .order_by(PartnerNode.id.asc())
            .all()
        )
        same_city = [n for n in candidates if order.city and n.city == order.city]
        same_province = [n for n in candidates if order.province and n.province == order.province]
        pool = same_city or same_province or []
        chosen = None
        if len(pool) == 1:
            chosen = pool[0]
        elif len(pool) > 1:
            chosen = sorted(pool, key=lambda n: n.id)[0]
        if chosen:
            chain.append({"stage": stage, "status": "assigned", "nodeId": chosen.id, "name": chosen.name, "province": chosen.province, "city": chosen.city, "match": "city" if chosen in same_city else "province"})
        else:
            chain.append({"stage": stage, "status": "unassigned", "reason": "NO_PARTNER_IN_REGION"})
    chain.append({"stage": "factory_sales_manager", "status": "pending_review", "role": "factory_sales_manager"})
    return chain


# ---------- inventory ledger ----------

MOVEMENT_TYPES = {"in", "out", "transfer"}


def branch_balance(db: Session, product_id: int, branch_id: str) -> int:
    rows = db.query(InventoryMovement).filter(InventoryMovement.product_id == product_id).all()
    total = 0
    for row in rows:
        if row.movement_type == "in" and row.branch_id == branch_id:
            total += row.quantity
        elif row.movement_type == "out" and row.branch_id == branch_id:
            total -= row.quantity
        elif row.movement_type == "transfer":
            if row.to_branch == branch_id:
                total += row.quantity
            if row.from_branch == branch_id:
                total -= row.quantity
    return total


def stock_summary(db: Session, product_id: int) -> dict[str, int]:
    rows = db.query(InventoryMovement).filter(InventoryMovement.product_id == product_id).all()
    balances: dict[str, int] = {}
    for row in rows:
        if row.movement_type == "in":
            balances[row.branch_id] = balances.get(row.branch_id, 0) + row.quantity
        elif row.movement_type == "out":
            balances[row.branch_id] = balances.get(row.branch_id, 0) - row.quantity
        elif row.movement_type == "transfer":
            if row.to_branch:
                balances[row.to_branch] = balances.get(row.to_branch, 0) + row.quantity
            if row.from_branch:
                balances[row.from_branch] = balances.get(row.from_branch, 0) - row.quantity
    return balances


def count_rows(db: Session) -> dict[str, int]:
    from . import models

    counts = {}
    for name, model in vars(models).items():
        if hasattr(model, "__tablename__") and hasattr(model, "id"):
            counts[model.__tablename__] = db.query(func.count(model.id)).scalar() or 0
        elif hasattr(model, "__tablename__") and name == "PlatformSetting":
            counts[model.__tablename__] = db.query(func.count(model.key)).scalar() or 0
    return counts
