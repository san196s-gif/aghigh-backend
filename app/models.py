"""SQLAlchemy models for the 3-tier platform. SQLite for local/test; PostgreSQL/PostGIS in production."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    email = Column(String(255), unique=True, nullable=True, index=True)
    mobile = Column(String(32), unique=True, nullable=True, index=True)
    password_hash = Column(String(255), nullable=True)
    full_name = Column(String(255), nullable=True)
    role_key = Column(String(64), nullable=False, default="customer", index=True)
    status = Column(String(32), nullable=False, default="active")  # active | pending_review | suspended
    auth_provider = Column(String(32), nullable=False, default="standalone")
    business_name = Column(String(255), nullable=True)
    trade_license = Column(String(128), nullable=True)
    province = Column(String(128), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Invite(Base):
    __tablename__ = "invites"
    id = Column(Integer, primary_key=True)
    email = Column(String(255), nullable=False, index=True)
    role_key = Column(String(64), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    invited_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    accepted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(Integer, primary_key=True)
    ts = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    actor_id = Column(Integer, nullable=True)
    actor_role = Column(String(64), nullable=True)
    action = Column(String(128), nullable=False)
    resource = Column(String(128), nullable=False)
    resource_id = Column(String(128), nullable=True)
    details = Column(JSON, nullable=True)
    ip = Column(String(64), nullable=True)
    prev_hash = Column(String(64), nullable=True)
    entry_hash = Column(String(64), nullable=False)


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"
    id = Column(Integer, primary_key=True)
    kind = Column(String(64), nullable=False)
    payload = Column(JSON, nullable=False, default=dict)
    requester_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    status = Column(String(32), nullable=False, default="pending")  # pending | approved | rejected | cancelled
    current_step = Column(Integer, nullable=False, default=0)
    steps = Column(JSON, nullable=False, default=list)  # [{role, decided_by, decided_at, decision, note}]
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    decided_at = Column(DateTime(timezone=True), nullable=True)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id = Column(Integer, primary_key=True)
    name = Column(String(128), nullable=False)
    prefix = Column(String(16), nullable=False, index=True)
    key_hash = Column(String(64), nullable=False, unique=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    quota_per_minute = Column(Integer, nullable=False, default=60)
    enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_used_at = Column(DateTime(timezone=True), nullable=True)


class PlatformSetting(Base):
    __tablename__ = "platform_settings"
    key = Column(String(128), primary_key=True)
    value = Column(JSON, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class ContactSubmission(Base):
    __tablename__ = "contact_submissions"
    id = Column(Integer, primary_key=True)
    kind = Column(String(32), nullable=False, default="contact")  # contact | jobs | branch
    name = Column(String(255), nullable=False)
    phone = Column(String(64), nullable=False)
    email = Column(String(255), nullable=True)
    message = Column(Text, nullable=False)
    terms_accepted = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class AnalyticsEvent(Base):
    __tablename__ = "analytics_events"
    id = Column(Integer, primary_key=True)
    event_name = Column(String(128), nullable=False, index=True)
    user_id = Column(Integer, nullable=True)
    session_id = Column(String(128), nullable=True)
    path = Column(String(255), nullable=True)
    props = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class PartnerNode(Base):
    """Agent / wholesaler / retailer node for the Iran smart map."""

    __tablename__ = "partner_nodes"
    id = Column(Integer, primary_key=True)
    kind = Column(String(32), nullable=False, index=True)  # agent | wholesaler | retailer
    name = Column(String(255), nullable=False)
    province = Column(String(128), nullable=False, index=True)
    city = Column(String(128), nullable=False, index=True)
    district = Column(String(128), nullable=True, index=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    service_radius_km = Column(Float, nullable=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    source = Column(String(64), nullable=False, default="unverified")
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class InventoryMovement(Base):
    __tablename__ = "inventory_movements"
    id = Column(Integer, primary_key=True)
    product_id = Column(Integer, nullable=False, index=True)
    branch_id = Column(String(64), nullable=False, index=True)
    movement_type = Column(String(16), nullable=False)  # in | out | transfer
    quantity = Column(Integer, nullable=False)  # positive for in/out, absolute for transfer
    from_branch = Column(String(64), nullable=True)
    to_branch = Column(String(64), nullable=True)
    note = Column(String(255), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True)
    code = Column(String(32), unique=True, nullable=False, index=True)
    order_type = Column(String(16), nullable=False, default="retail")  # retail | custom | bulk
    customer_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    province = Column(String(128), nullable=True)
    city = Column(String(128), nullable=True)
    status = Column(String(32), nullable=False, default="pending_route")
    route_chain = Column(JSON, nullable=False, default=list)
    total_irt = Column(Integer, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    items = relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")


class OrderItem(Base):
    __tablename__ = "order_items"
    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    product_id = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False, default=1)
    weight_g = Column(Float, nullable=True)
    unit_price_irt = Column(Integer, nullable=True)
    order = relationship("Order", back_populates="items")


class TryOnAsset(Base):
    __tablename__ = "tryon_assets"
    id = Column(String(64), primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    session_id = Column(String(128), nullable=True, index=True)
    mime = Column(String(64), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    storage_key = Column(String(255), nullable=False)
    kind = Column(String(32), nullable=False, default="input")  # input | output | mask
    render_mode = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    delete_reason = Column(String(32), nullable=True)  # manual | ttl | user_delete


class Ticket(Base):
    __tablename__ = "tickets"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    subject = Column(String(255), nullable=False)
    body = Column(Text, nullable=False)
    status = Column(String(32), nullable=False, default="open")
    priority = Column(String(16), nullable=False, default="normal")
    assigned_to = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Complaint(Base):
    __tablename__ = "complaints"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    order_code = Column(String(64), nullable=True)
    subject = Column(String(255), nullable=False)
    body = Column(Text, nullable=False)
    status = Column(String(32), nullable=False, default="open")
    resolution = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class FollowUp(Base):
    __tablename__ = "follow_ups"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    channel = Column(String(16), nullable=False, default="in-app")
    due_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(16), nullable=False, default="open")
    note = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class LoyaltyAccount(Base):
    __tablename__ = "loyalty_accounts"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False)
    points = Column(Integer, nullable=False, default=0)
    tier = Column(String(32), nullable=False, default="base")
    updated_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Discount(Base):
    __tablename__ = "discounts"
    id = Column(Integer, primary_key=True)
    code = Column(String(64), unique=True, nullable=False)
    percent = Column(Integer, nullable=False)
    target_role = Column(String(64), nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class AlertNotification(Base):
    __tablename__ = "alerts"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    channel = Column(String(16), nullable=False, default="in-app")  # in-app | sms | email
    subject = Column(String(255), nullable=False)
    body = Column(Text, nullable=False)
    status = Column(String(32), nullable=False, default="stored")  # stored | blocked_missing_key | sent
    code = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class CopyDraft(Base):
    __tablename__ = "copy_drafts"
    id = Column(Integer, primary_key=True)
    product_id = Column(Integer, nullable=True)
    kind = Column(String(32), nullable=False, default="product_copy")
    content = Column(Text, nullable=False)
    status = Column(String(32), nullable=False, default="draft")  # draft | approved | rejected
    created_by = Column(Integer, nullable=True)
    approved_by = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    approved_at = Column(DateTime(timezone=True), nullable=True)


class CatalogShare(Base):
    __tablename__ = "catalog_shares"
    __table_args__ = (UniqueConstraint("token", name="uq_catalog_share_token"),)
    id = Column(Integer, primary_key=True)
    token = Column(String(64), nullable=False, index=True)
    title = Column(String(255), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    product_ids = Column(JSON, nullable=False, default=list)
    active = Column(Boolean, nullable=False, default=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Campaign(Base):
    __tablename__ = "campaigns"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    channel = Column(String(64), nullable=False, default="referral")
    status = Column(String(32), nullable=False, default="draft")
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Referral(Base):
    __tablename__ = "referrals"
    id = Column(Integer, primary_key=True)
    code = Column(String(32), unique=True, nullable=False, index=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id"), nullable=True)
    uses = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
