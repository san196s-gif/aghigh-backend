"""Commerce distribution tier: role portals, order routing, inventory ledger, branch-stock checkout."""
from __future__ import annotations

import secrets

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..deps import get_db, get_settings, require_permission
from ..models import InventoryMovement, Order, OrderItem, PartnerNode, User, utcnow
from ..pricing import PricingError, calculate_quote
from ..rbac import (
    ROLE_FAMILY, ROLE_PERMISSIONS, ROLE_TITLES_FA, can_view_wholesale_price, has_permission,
)
from ..services import (
    MOVEMENT_TYPES, add_audit, branch_balance, build_route_chain, find_product, load_products,
    stock_summary, write_products,
)

router = APIRouter(prefix="/api/v1/commerce", tags=["commerce"])

SECTION_BY_PERMISSION = {
    "catalog:view": "catalog",
    "products:manage": "product_management",
    "orders:view": "orders",
    "inventory:view": "inventory",
    "pricing_wholesale:view": "trade_pricing",
    "geo:view": "geo",
    "analytics_sales:view": "sales_analytics",
    "analytics_financial:view": "financial_analytics",
    "crm:view": "crm",
    "support:view": "support",
    "marketing:view": "marketing",
    "content:view": "content",
    "approvals:view": "approvals",
    "audit:view": "audit",
    "users:view": "users",
    "api_keys:view": "api_keys",
    "backup:view": "backup",
    "settings:view": "settings",
    "vto:view": "virtual_try_on",
    "catalog_share:view": "catalog_shares",
}


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def order_public(order: Order) -> dict:
    return {
        "id": order.id, "code": order.code, "orderType": order.order_type, "status": order.status,
        "customerId": order.customer_id, "province": order.province, "city": order.city,
        "routeChain": order.route_chain or [], "totalIRT": order.total_irt,
        "items": [{"productId": i.product_id, "quantity": i.quantity, "weightG": i.weight_g, "unitPriceIRT": i.unit_price_irt} for i in order.items],
        "createdAt": order.created_at.isoformat(),
    }


@router.get("/portal/{role_key}")
def portal(role_key: str, request: Request, user: User = Depends(require_permission("catalog:view")), db: Session = Depends(get_db)):
    if role_key != user.role_key and not has_permission(user.role_key, "users:view"):
        raise HTTPException(status_code=403, detail={"code": "ROLE_ISOLATION", "message": "هر نقش فقط به پرتال خود دسترسی دارد."})
    if role_key not in ROLE_PERMISSIONS:
        raise HTTPException(status_code=404, detail={"code": "ROLE_NOT_FOUND"})
    perms = ROLE_PERMISSIONS[role_key]
    sections = []
    for perm, section in SECTION_BY_PERMISSION.items():
        # Sensitive panels are pruned completely when the role lacks the permission.
        if perm in perms and section not in sections:
            if perm.startswith("analytics_financial") and role_key not in {"finance_manager", "accountant", "treasury", "tax_officer", "cfo", "ceo", "board_viewer", "agent_finance", "wholesale_finance"}:
                continue
            sections.append(section)
    # cap above-the-fold KPI cards at 4
    kpis = []
    if "orders:view" in perms:
        q = db.query(Order)
        if ROLE_FAMILY.get(role_key) in ("retail", "wholesale") and role_key in ("retailer", "retailer_clerk", "retailer_manager", "wholesale_partner", "wholesale_sales", "wholesale_warehouse"):
            q = q.filter(Order.created_by == user.id)
        kpis.append({"key": "orders", "label": "سفارش‌ها", "value": q.count()})
    if "inventory:view" in perms:
        kpis.append({"key": "stock_movements", "label": "گردش انبار", "value": db.query(InventoryMovement).count()})
    if "geo:view" in perms:
        kpis.append({"key": "network_nodes", "label": "نقاط شبکه", "value": db.query(PartnerNode).count()})
    kpis = kpis[:4]
    return {
        "ok": True, "role": role_key, "title": ROLE_TITLES_FA.get(role_key, role_key), "family": ROLE_FAMILY.get(role_key),
        "sections": sections, "kpis": kpis, "maxPrimaryCtas": 1,
        "permittedActions": {
            action: sorted(p.split(":", 1)[0] for p in perms if p.endswith(f":{action}"))
            for action in ("view", "create", "edit", "approve", "delete", "export")
        },
        "wholesalePriceAccess": can_view_wholesale_price(user) if role_key == user.role_key else False,
        "onlineCheckout": bool(get_settings(request).feature_flags.get("salesPhaseCheckoutGateway")),
        "marketingBannersAllowed": False,
    }


class OrderItemBody(BaseModel):
    product_id: int
    quantity: int = Field(default=1, ge=1, le=1000)


class OrderBody(BaseModel):
    order_type: str = "retail"
    items: list[OrderItemBody] = Field(min_length=1)
    province: str | None = None
    city: str | None = None
    customer_id: int | None = None


@router.post("/orders", status_code=201)
def create_order(body: OrderBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("orders:create"))):
    if body.order_type not in ("retail", "custom", "bulk"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_ORDER_TYPE"})
    settings = get_settings(request)
    items: list[OrderItem] = []
    total = 0
    for it in body.items:
        p = find_product(it.product_id)
        if not p:
            raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND", "productId": it.product_id})
        try:
            quote = calculate_quote(
                weight_g=(p.get("weightG") or 0) * it.quantity,
                rate_per_gram_irt=settings.gold_fixture["ratePerGramIRT"], rate_timestamp=settings.gold_fixture["rateTimestamp"],
            )
        except PricingError as exc:
            raise HTTPException(status_code=422, detail={"code": exc.code, "message": exc.message}) from exc
        unit = int(round(quote["totalIRT"] / it.quantity))
        total += quote["totalIRT"]
        items.append(OrderItem(product_id=it.product_id, quantity=it.quantity, weight_g=p.get("weightG"), unit_price_irt=unit))
    order = Order(
        code=f"ORD-{secrets.token_hex(4).upper()}", order_type=body.order_type,
        customer_id=body.customer_id or user.id, province=body.province or user.province, city=body.city,
        status="pending_route", total_irt=total, created_by=user.id, items=items,
    )
    db.add(order)
    db.flush()
    chain = build_route_chain(db, order)
    order.route_chain = chain
    if any(step.get("status") == "unassigned" for step in chain):
        order.status = "pending_partner_assignment"
    add_audit(db, actor=user, action="orders.created", resource="order", resource_id=order.code, details={"orderType": body.order_type, "route": [s["stage"] + ":" + s["status"] for s in chain]}, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "order": order_public(order)}


def _order_scope_query(db: Session, user: User):
    q = db.query(Order)
    if has_permission(user.role_key, "users:view") or user.role_key in ("agent_manager", "wholesale_manager", "factory_sales_manager", "retailer_manager"):
        return q
    return q.filter(Order.created_by == user.id)


@router.get("/orders")
def list_orders(db: Session = Depends(get_db), user: User = Depends(require_permission("orders:view"))):
    rows = _order_scope_query(db, user).order_by(Order.id.desc()).all()
    return {"ok": True, "orders": [order_public(o) for o in rows]}


@router.get("/orders/{order_id}")
def get_order(order_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission("orders:view"))):
    rows = _order_scope_query(db, user).filter(Order.id == order_id).all()
    if not rows:
        raise HTTPException(status_code=404, detail={"code": "ORDER_NOT_FOUND"})
    return {"ok": True, "order": order_public(rows[0])}


@router.post("/orders/{order_id}/approve")
def approve_order(order_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("orders:approve"))):
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail={"code": "ORDER_NOT_FOUND"})
    if order.status in ("approved_routed", "cancelled"):
        raise HTTPException(status_code=409, detail={"code": "INVALID_ORDER_STATE", "status": order.status})
    order.status = "approved_routed"
    add_audit(db, actor=user, action="orders.approved", resource="order", resource_id=order.code, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "order": order_public(order)}


@router.get("/pricing/wholesale")
def wholesale_quote(request: Request, product_id: str, user: User = Depends(require_permission("catalog:view"))):
    if not can_view_wholesale_price(user):
        raise HTTPException(status_code=403, detail={"code": "WHOLESALE_PRICE_FORBIDDEN", "price_visibility": "login_required", "message": "قیمت همکاری فقط برای حساب تأییدشده همکاری است."})
    p = find_product(product_id)
    if not p:
        raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND"})
    settings = get_settings(request)
    quote = calculate_quote(weight_g=p.get("weightG") or 0, rate_per_gram_irt=settings.gold_fixture["ratePerGramIRT"], rate_timestamp=settings.gold_fixture["rateTimestamp"])
    return {"ok": True, "productId": p["id"], "code": p["code"], "quote": quote, "priceVisibility": "wholesale_approved"}


class MovementBody(BaseModel):
    product_id: int
    branch_id: str | None = None
    from_branch: str | None = None
    to_branch: str | None = None
    movement_type: str
    quantity: int = Field(gt=0)
    note: str | None = None


@router.post("/inventory/movements", status_code=201)
def create_movement(body: MovementBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("inventory:create"))):
    if body.movement_type not in MOVEMENT_TYPES:
        raise HTTPException(status_code=422, detail={"code": "INVALID_MOVEMENT_TYPE"})
    if not find_product(body.product_id):
        raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND"})
    if body.movement_type == "in":
        branch = body.branch_id or body.to_branch
        if not branch:
            raise HTTPException(status_code=422, detail={"code": "BRANCH_REQUIRED"})
        mv = InventoryMovement(product_id=body.product_id, branch_id=branch, movement_type="in", quantity=body.quantity, to_branch=branch, note=body.note, created_by=user.id)
    elif body.movement_type == "out":
        branch = body.branch_id or body.from_branch
        if not branch:
            raise HTTPException(status_code=422, detail={"code": "BRANCH_REQUIRED"})
        available = branch_balance(db, body.product_id, branch)
        if available < body.quantity:
            raise HTTPException(status_code=409, detail={"code": "INSUFFICIENT_STOCK", "available": available, "requested": body.quantity})
        mv = InventoryMovement(product_id=body.product_id, branch_id=branch, movement_type="out", quantity=body.quantity, from_branch=branch, note=body.note, created_by=user.id)
    else:  # transfer
        source = body.from_branch or body.branch_id
        if not source or not body.to_branch:
            raise HTTPException(status_code=422, detail={"code": "TRANSFER_BRANCHES_REQUIRED"})
        if source == body.to_branch:
            raise HTTPException(status_code=422, detail={"code": "TRANSFER_SAME_BRANCH"})
        available = branch_balance(db, body.product_id, source)
        if available < body.quantity:
            raise HTTPException(status_code=409, detail={"code": "INSUFFICIENT_STOCK", "available": available, "requested": body.quantity})
        mv = InventoryMovement(product_id=body.product_id, branch_id=source, movement_type="transfer", quantity=body.quantity, from_branch=source, to_branch=body.to_branch, note=body.note, created_by=user.id)
    db.add(mv)
    db.flush()
    add_audit(db, actor=user, action="inventory.movement_created", resource="inventory", resource_id=mv.id, details={"productId": body.product_id, "type": body.movement_type, "quantity": body.quantity, "branch": mv.branch_id, "from": mv.from_branch, "to": mv.to_branch}, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "movementId": mv.id, "balances": stock_summary(db, body.product_id)}


@router.get("/inventory")
def inventory(request: Request, product_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(require_permission("inventory:view"))):
    if product_id is not None:
        return {"ok": True, "productId": product_id, "balances": stock_summary(db, product_id), "ledgerVersion": 1}
    product_ids = [row[0] for row in db.query(InventoryMovement.product_id).distinct().all()]
    return {"ok": True, "products": [{"productId": pid, "balances": stock_summary(db, pid)} for pid in product_ids], "ledgerVersion": 1}


@router.get("/inventory/ledger")
def inventory_ledger(product_id: int | None = None, branch_id: str | None = None, db: Session = Depends(get_db), user: User = Depends(require_permission("inventory:view"))):
    q = db.query(InventoryMovement)
    if product_id is not None:
        q = q.filter(InventoryMovement.product_id == product_id)
    if branch_id:
        q = q.filter((InventoryMovement.branch_id == branch_id) | (InventoryMovement.from_branch == branch_id) | (InventoryMovement.to_branch == branch_id))
    rows = q.order_by(InventoryMovement.id.asc()).all()
    return {"ok": True, "entries": [
        {"id": r.id, "productId": r.product_id, "branchId": r.branch_id, "type": r.movement_type, "quantity": r.quantity, "fromBranch": r.from_branch, "toBranch": r.to_branch, "note": r.note, "createdBy": r.created_by, "createdAt": r.created_at.isoformat()}
        for r in rows
    ]}


class CheckoutValidateBody(BaseModel):
    order_type: str = "retail"
    branch_id: str
    product_id: int
    quantity: int = Field(default=1, ge=1)


@router.post("/checkout/validate")
def checkout_validate(body: CheckoutValidateBody, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("catalog:view"))):
    settings = get_settings(request)
    if body.order_type not in ("retail", "custom"):
        raise HTTPException(status_code=422, detail={"code": "INVALID_ORDER_TYPE"})
    if not settings.feature_flags.get("salesPhaseCheckoutGateway"):
        raise HTTPException(status_code=403, detail={
            "code": "NEEDS_ASSETS_OR_KEYS", "feature": "salesPhaseCheckoutGateway",
            "requiredAssets": ["PAYMENT_MERCHANT_KEY", "branch stock feed/API", "shipping contract"],
            "message": "سفارش آنلاین فروش تا تأمین کلید درگاه پرداخت و خوراک موجودی شعب غیرفعال است.",
        })
    balances = stock_summary(db, body.product_id)
    stock = balances.get(body.branch_id, 0)
    if stock <= 0:
        raise HTTPException(status_code=409, detail={"code": "BRANCH_STOCK_UNAVAILABLE", "branchId": body.branch_id, "stock": stock, "gatewayRouted": False})
    if stock < body.quantity:
        raise HTTPException(status_code=409, detail={"code": "OUT_OF_STOCK", "branchId": body.branch_id, "stock": stock, "requested": body.quantity, "gatewayRouted": False})
    if not settings.key_present("payment"):
        raise HTTPException(status_code=409, detail={
            "code": "PAYMENT_GATEWAY_UNAVAILABLE", "route": "branch", "stockConfirmed": True, "stock": stock,
            "gatewayRouted": False, "message": "موجودی شعبه تأیید شد اما کلید درگاه پرداخت متصل نیست؛ سفارش به مسیر شعبه هدایت می‌شود.",
        })
    return {"ok": True, "route": "gateway", "gatewayRouted": True, "stockConfirmed": True, "stock": stock, "gatewayAdapterTested": False}


# ---------- developer-only product catalog management ----------

@router.get("/products")
def list_products_admin(user: User = Depends(require_permission("products:manage"))):
    return {"ok": True, "products": load_products()}


@router.post("/products", status_code=201)
def create_product(body: dict, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("products:manage"))):
    products = [dict(p) for p in load_products()]
    new_id = body.get("id")
    if new_id is None:
        new_id = max((int(p.get("id") or 0) for p in products), default=0) + 1
    new_id = int(new_id)
    if any(int(p.get("id") or 0) == new_id for p in products):
        raise HTTPException(status_code=409, detail={"code": "PRODUCT_ID_EXISTS", "productId": new_id})
    body = dict(body)
    body["id"] = new_id
    body.setdefault("key", str(new_id))
    if not body.get("slug"):
        body["slug"] = f"product-{new_id}"
    if not body.get("permalink"):
        body["permalink"] = f"/product/{body['slug']}/"
    products.append(body)
    write_products(products)
    add_audit(db, actor=user, action="products.created", resource="product", resource_id=new_id, details={"name": body.get("name")}, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "product": body}


@router.put("/products/{product_id}")
def update_product(product_id: int, body: dict, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("products:manage"))):
    products = [dict(p) for p in load_products()]
    for i, p in enumerate(products):
        if int(p.get("id") or 0) == int(product_id):
            updated = {**p, **(body or {})}
            updated["id"] = int(product_id)
            products[i] = updated
            write_products(products)
            add_audit(db, actor=user, action="products.updated", resource="product", resource_id=product_id, details={"fields": sorted((body or {}).keys())}, ip=_client_ip(request))
            db.commit()
            return {"ok": True, "product": updated}
    raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND", "productId": product_id})


@router.delete("/products/{product_id}")
def delete_product(product_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_permission("products:manage"))):
    products = [dict(p) for p in load_products()]
    kept = [p for p in products if int(p.get("id") or 0) != int(product_id)]
    if len(kept) == len(products):
        raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND", "productId": product_id})
    write_products(kept)
    add_audit(db, actor=user, action="products.deleted", resource="product", resource_id=product_id, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "deleted": product_id, "remaining": len(kept)}


@router.put("/products")
def replace_products(request: Request, body: list = Body(...), db: Session = Depends(get_db), user: User = Depends(require_permission("products:manage"))):
    if not isinstance(body, list):
        raise HTTPException(status_code=422, detail={"code": "INVALID_PRODUCTS_PAYLOAD"})
    write_products(body)
    add_audit(db, actor=user, action="products.replaced", resource="product", resource_id="all", details={"count": len(body)}, ip=_client_ip(request))
    db.commit()
    return {"ok": True, "count": len(body)}
