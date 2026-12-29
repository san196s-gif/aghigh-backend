"""50-role RBAC in 10 logical families with granular view/create/edit/approve/delete/export permissions.

Roles are architectural role definitions extracted from the platform specification (not claims about
real employees or real identities). Guests have no role and never receive wholesale prices.
"""
from __future__ import annotations

from typing import Iterable

ROLE_FAMILIES: dict[str, list[str]] = {
    "customer": ["customer", "customer_vip", "customer_corporate", "customer_loyal"],
    "retail": ["retailer", "retailer_manager", "retailer_clerk", "retailer_analyst"],
    "agent": ["sales_agent", "agent_manager", "agent_sales", "agent_inventory", "agent_finance"],
    "wholesale": ["wholesale_partner", "wholesale_manager", "wholesale_sales", "wholesale_warehouse", "wholesale_finance"],
    "factory": [
        "factory_sales_manager", "factory_planner", "factory_production", "factory_qc",
        "factory_warehouse", "factory_designer", "factory_shipping",
    ],
    "finance": ["finance_manager", "accountant", "treasury", "pricing_analyst", "tax_officer"],
    "marketing": ["marketing_manager", "content_editor", "seo_specialist", "campaign_manager", "social_media"],
    "crm": ["crm_manager", "support_agent", "after_sales_agent", "call_center_agent", "csat_analyst"],
    "technology": ["platform_admin", "security_admin", "devops_engineer", "data_analyst", "bi_analyst", "ai_engineer"],
    "executive": ["ceo", "coo", "cfo", "board_viewer"],
}

ROLE_TITLES_FA: dict[str, str] = {
    "customer": "مشتری حقیقی",
    "customer_vip": "مشتری ویژه",
    "customer_corporate": "مشتری سازمانی",
    "customer_loyal": "مشتری وفادار",
    "retailer": "خرده‌فروش",
    "retailer_manager": "مدیر خرده‌فروش",
    "retailer_clerk": "کارشناس فروش خرده",
    "retailer_analyst": "تحلیلگر خرده‌فروش",
    "sales_agent": "نماینده فروش",
    "agent_manager": "مدیر نمایندگی",
    "agent_sales": "فروش نمایندگی",
    "agent_inventory": "انبار نمایندگی",
    "agent_finance": "مالی نمایندگی",
    "wholesale_partner": "همکار عمده (بنکدار)",
    "wholesale_manager": "مدیر عمده‌فروشی",
    "wholesale_sales": "فروش عمده",
    "wholesale_warehouse": "انبار عمده",
    "wholesale_finance": "مالی عمده",
    "factory_sales_manager": "مدیر فروش کارخانه",
    "factory_planner": "برنامه‌ریز تولید",
    "factory_production": "تولید",
    "factory_qc": "کنترل کیفیت",
    "factory_warehouse": "انبار کارخانه",
    "factory_designer": "طراح محصول",
    "factory_shipping": "ارسال کارخانه",
    "finance_manager": "مدیر مالی",
    "accountant": "حسابدار",
    "treasury": "خزانه‌داری",
    "pricing_analyst": "تحلیلگر قیمت‌گذاری",
    "tax_officer": "کارشناس مالیاتی",
    "marketing_manager": "مدیر بازاریابی",
    "content_editor": "ویرایشگر محتوا",
    "seo_specialist": "کارشناس سئو",
    "campaign_manager": "مدیر کمپین",
    "social_media": "مدیر شبکه‌های اجتماعی",
    "crm_manager": "مدیر ارتباط با مشتری",
    "support_agent": "کارشناس پشتیبانی",
    "after_sales_agent": "کارشناس پس از فروش",
    "call_center_agent": "کارشناس مرکز تماس",
    "csat_analyst": "تحلیلگر رضایت مشتری",
    "platform_admin": "مدیر پلتفرم",
    "security_admin": "مدیر امنیت",
    "devops_engineer": "مهندس زیرساخت",
    "data_analyst": "تحلیلگر داده",
    "bi_analyst": "تحلیلگر هوش تجاری",
    "ai_engineer": "مهندس هوش مصنوعی",
    "ceo": "مدیرعامل",
    "coo": "مدیر عملیات",
    "cfo": "مدیر مالی ارشد",
    "board_viewer": "بازبین هیئت‌مدیره",
}

ALL_ACTIONS = ("view", "create", "edit", "approve", "delete", "export")

ALL_PERMISSIONS: set[str] = {
    f"{resource}:{action}"
    for resource in (
        "catalog", "pricing_retail", "pricing_wholesale", "orders", "inventory", "geo",
        "analytics_sales", "analytics_financial", "users", "roles", "audit", "approvals",
        "api_keys", "backup", "crm", "support", "marketing", "content", "ai", "settings",
        "vto", "gateway", "catalog_share",
    )
    for action in ALL_ACTIONS
} | {"backup:restore", "inventory:transfer", "products:manage"}


def P(*items: str) -> set[str]:
    return set(items)


CUSTOMER_BASE = P("catalog:view", "pricing_retail:view", "vto:view", "vto:create", "vto:delete", "support:view", "support:create")

FAMILY_BASE: dict[str, set[str]] = {
    "customer": set(CUSTOMER_BASE),
    "retail": P(
        "catalog:view", "pricing_retail:view", "orders:view", "orders:create", "inventory:view",
        "crm:view", "crm:create", "support:view", "support:create", "vto:view", "vto:create", "vto:delete",
        "catalog_share:view",
    ),
    "agent": P(
        "catalog:view", "pricing_retail:view", "pricing_wholesale:view", "orders:view", "orders:create",
        "orders:edit", "inventory:view", "inventory:create", "inventory:transfer", "geo:view",
        "analytics_sales:view", "crm:view", "crm:create", "crm:edit", "approvals:view",
        "approvals:create", "catalog_share:view",
    ),
    "wholesale": P(
        "catalog:view", "pricing_wholesale:view", "orders:view", "orders:create", "orders:edit",
        "inventory:view", "inventory:create", "inventory:transfer", "geo:view", "analytics_sales:view",
        "crm:view", "crm:create", "crm:edit", "catalog_share:view",
        "vto:view", "vto:create", "vto:delete",
    ),
    "factory": P(
        "catalog:view", "orders:view", "inventory:view", "inventory:create", "inventory:transfer",
        "analytics_sales:view",
    ),
    "finance": P(
        "pricing_retail:view", "pricing_wholesale:view", "analytics_financial:view", "analytics_sales:view",
        "orders:view", "inventory:view", "audit:view",
    ),
    "marketing": P("catalog:view", "marketing:view", "marketing:create", "content:view", "content:create", "analytics_sales:view", "crm:view", "catalog_share:view"),
    "crm": P("crm:view", "crm:create", "crm:edit", "support:view", "support:create", "support:edit", "orders:view", "catalog:view"),
    "technology": P("catalog:view", "analytics_sales:view", "geo:view", "settings:view", "api_keys:view"),
    "executive": P(
        "catalog:view", "orders:view", "inventory:view", "geo:view", "analytics_sales:view", "analytics_sales:export",
        "analytics_financial:view", "analytics_financial:export", "audit:view", "audit:export", "crm:view",
        "approvals:view", "approvals:approve", "backup:view", "api_keys:view",
    ),
}

ROLE_EXTRA: dict[str, set[str]] = {
    "customer_vip": P("support:view"),
    "customer_loyal": P("support:view"),
    "retailer": P("orders:create"),
    "retailer_manager": P("orders:approve", "orders:edit", "crm:edit", "analytics_sales:view"),
    "retailer_clerk": P("orders:create", "orders:edit"),
    "retailer_analyst": P("analytics_sales:view", "analytics_sales:export"),
    "sales_agent": P("orders:create", "approvals:create"),
    "agent_manager": P("orders:approve", "orders:export", "inventory:edit", "approvals:approve", "analytics_sales:export", "crm:export", "api_keys:create", "api_keys:view"),
    "agent_sales": P("orders:create", "crm:create"),
    "agent_inventory": P("inventory:edit", "inventory:export", "inventory:transfer"),
    "agent_finance": P("analytics_financial:view", "audit:view"),
    "wholesale_partner": P("orders:approve", "inventory:export", "api_keys:create"),
    "wholesale_manager": P("orders:approve", "orders:export", "inventory:edit", "inventory:export", "approvals:approve", "analytics_sales:export", "crm:export", "catalog_share:create", "api_keys:create"),
    "wholesale_sales": P("orders:create", "crm:create"),
    "wholesale_warehouse": P("inventory:edit", "inventory:export"),
    "wholesale_finance": P("analytics_financial:view", "audit:view"),
    "factory_sales_manager": P(
        "pricing_wholesale:view", "orders:approve", "orders:export", "analytics_sales:export",
        "approvals:view", "approvals:approve", "catalog_share:create", "ai:view",
    ),
    "factory_planner": P("analytics_sales:export", "inventory:view"),
    "factory_production": P("inventory:create"),
    "factory_qc": P("inventory:edit", "catalog:edit"),
    "factory_warehouse": P("inventory:transfer", "inventory:export"),
    "factory_designer": P("catalog:create", "catalog:edit", "content:create", "ai:view", "ai:create"),
    "factory_shipping": P("orders:edit"),
    "finance_manager": P("analytics_financial:export", "pricing_wholesale:view", "audit:export", "approvals:approve", "orders:export"),
    "accountant": P("analytics_financial:view", "audit:view"),
    "treasury": P("analytics_financial:view", "analytics_financial:export"),
    "pricing_analyst": P("pricing_retail:view", "pricing_wholesale:view", "pricing_retail:edit", "pricing_wholesale:edit", "analytics_financial:view", "catalog:edit"),
    "tax_officer": P("analytics_financial:export", "orders:export"),
    "marketing_manager": P("marketing:edit", "marketing:approve", "content:edit", "content:approve", "marketing:export", "catalog_share:create"),
    "content_editor": P("content:edit", "ai:view"),
    "seo_specialist": P("catalog:edit", "content:edit", "analytics_sales:view"),
    "campaign_manager": P("marketing:edit", "marketing:export", "analytics_sales:export"),
    "social_media": P("marketing:edit"),
    "crm_manager": P("crm:edit", "crm:approve", "crm:delete", "crm:export", "support:approve", "tickets:view") - {"tickets:view"},
    "support_agent": P("support:edit", "crm:view", "crm:create"),
    "after_sales_agent": P("crm:edit", "support:edit", "support:approve"),
    "call_center_agent": P("crm:create", "crm:edit", "crm:view"),
    "csat_analyst": P("analytics_sales:view", "crm:view", "crm:export"),
    "platform_admin": set(ALL_PERMISSIONS) - {"analytics_financial:view", "analytics_financial:export"},
    "security_admin": P(
        "users:view", "users:edit", "roles:view", "roles:edit", "audit:view", "audit:export",
        "api_keys:view", "api_keys:edit", "api_keys:delete", "settings:view", "settings:edit",
        "backup:view", "backup:create",
    ),
    "devops_engineer": P("backup:view", "backup:create", "backup:restore", "api_keys:view", "api_keys:create", "settings:view", "settings:edit", "gateway:view", "products:manage"),
    "data_analyst": P("analytics_sales:view", "analytics_sales:export", "geo:view", "geo:create"),
    "bi_analyst": P("analytics_sales:view", "analytics_sales:export", "geo:view", "geo:create", "crm:view", "crm:export", "inventory:view"),
    "ai_engineer": P("ai:view", "ai:create", "ai:edit", "content:create", "roles:view"),
    "ceo": P("approvals:approve", "backup:view", "settings:view", "pricing_wholesale:view", "api_keys:view"),
    "coo": P("orders:view", "orders:export", "inventory:view", "inventory:export", "geo:view", "crm:view", "approvals:approve", "settings:view", "pricing_wholesale:view"),
    "cfo": P("pricing_wholesale:view", "approvals:approve", "backup:view", "settings:view", "api_keys:view"),
    "board_viewer": P("marketing:view", "content:view"),
}

# CEO/executive view should not automatically include financial unless explicitly granted above.
ROLE_PERMISSIONS: dict[str, set[str]] = {}
ROLE_FAMILY: dict[str, str] = {}
for _family, _roles in ROLE_FAMILIES.items():
    for _role in _roles:
        ROLE_PERMISSIONS[_role] = set(FAMILY_BASE[_family]) | set(ROLE_EXTRA.get(_role, set()))
        ROLE_FAMILY[_role] = _family

# keep only known permissions
for _role, _perms in list(ROLE_PERMISSIONS.items()):
    ROLE_PERMISSIONS[_role] = {p for p in _perms if p in ALL_PERMISSIONS}

ALL_ROLES: list[str] = [r for roles in ROLE_FAMILIES.values() for r in roles]

assert len(ALL_ROLES) == 50, f"expected 50 roles, got {len(ALL_ROLES)}"
assert len(set(ALL_ROLES)) == 50, "duplicate role keys"

# guest capabilities are deliberately narrow
GUEST_PERMISSIONS: set[str] = P("catalog:view", "pricing_retail:view")

WHOLESALE_PRICE_PERMISSION = "pricing_wholesale:view"
FINANCIAL_ANALYTICS_PERMISSION = "analytics_financial:view"

ROLE_META: dict[str, dict] = {
    role: {
        "key": role,
        "family": ROLE_FAMILY[role],
        "title_fa": ROLE_TITLES_FA.get(role, role),
        "permissions": sorted(ROLE_PERMISSIONS[role]),
        "groups": {
            action: sorted(p.split(":", 1)[0] for p in ROLE_PERMISSIONS[role] if p.endswith(f":{action}"))
            for action in ALL_ACTIONS
        },
    }
    for role in ALL_ROLES
}


def role_permissions(role: str | None) -> set[str]:
    if not role:
        return set(GUEST_PERMISSIONS)
    return set(ROLE_PERMISSIONS.get(role, set()))


def has_permission(role: str | None, permission: str) -> bool:
    return permission in role_permissions(role)


def roles_with_permission(permission: str) -> list[str]:
    return [r for r in ALL_ROLES if permission in ROLE_PERMISSIONS[r]]


def can_view_wholesale_price(user) -> bool:
    """Role permission plus account approval. Pending applicants never gain price access."""
    if user is None:
        return False
    if getattr(user, "status", None) != "active":
        return False
    return has_permission(getattr(user, "role_key", None), WHOLESALE_PRICE_PERMISSION)


def can_view_financial_analytics(role: str | None) -> bool:
    return has_permission(role, FINANCIAL_ANALYTICS_PERMISSION)


def serializable_roles() -> list[dict]:
    return [ROLE_META[r] for r in ALL_ROLES]


def is_known_role(role: str) -> bool:
    return role in ROLE_PERMISSIONS
