"""Gated module descriptors. States are honest: blocked modules never pretend to work."""
from __future__ import annotations


def module_descriptors(settings) -> dict:
    flags = settings.feature_flags
    has_ai = settings.key_present("ai")
    has_payment = settings.key_present("payment")
    has_social = settings.key_present("social")
    meshes = _mesh_summary()
    return {
        "viewer3d": {
            "title": "نمایش سه‌بعدی محصول",
            "enabled": bool(flags.get("viewer3d")),
            "state": "ENABLED" if flags.get("viewer3d") else "NEEDS_ASSETS_OR_KEYS",
            "meshStatus": "BLOCKED_MISSING_3D_MESH",
            "requiredAssets": ["GLB/USDZ mesh per SKU", "purity/color/finish/gemstone variants", "reference weight metadata"],
            "meshManifest": meshes,
            "missingInput": "هیچ فایل GLB/USDZ واقعی برای محصولات موجود نیست.",
        },
        "virtualTryOn": {
            "title": "پروتز مجازی (Virtual Try-On)",
            "enabled": bool(flags.get("virtualTryOn")),
            "state": "SYNTHETIC_FALLBACK" if flags.get("virtualTryOn") else "NEEDS_ASSETS_OR_KEYS",
            "calibrationStatus": "NEEDS_CALIBRATION_ASSETS",
            "meshStatus": "BLOCKED_MISSING_3D_MESH",
            "retentionHours": settings.vto_retention_hours,
            "privatePerUser": True,
            "autoDelete": True,
            "requiredAssets": ["per-SKU 3D mesh", "depth/calibration map", "camera/photo storage approval"],
            "missingInput": "دارایی‌های کالیبراسیون عمق و مش سه‌بعدی هر SKU موجود نیست؛ خروجی فعلی SYNTHETIC_FALLBACK است.",
        },
        "aiSearch": {
            "title": "جستجوی معنایی", "enabled": bool(flags.get("aiSearch")), "ready": bool(flags.get("aiSearch") and has_ai),
            "state": "ENABLED" if flags.get("aiSearch") and has_ai else "NEEDS_ASSETS_OR_KEYS",
            "missingKeys": [] if has_ai else ["ai"], "requiredAssets": ["AI_API_KEY", "vector index"],
        },
        "aiAssistant": {
            "title": "دستیار مشتری", "enabled": bool(flags.get("aiAssistant")), "ready": bool(flags.get("aiAssistant") and has_ai),
            "state": "ENABLED" if flags.get("aiAssistant") and has_ai else "NEEDS_ASSETS_OR_KEYS",
            "missingKeys": [] if has_ai else ["ai"], "requiredAssets": ["AI_API_KEY", "approved knowledge base"],
        },
        "aiDesignStudio": {
            "title": "استودیو طراحی هوشمند", "enabled": bool(flags.get("aiDesignStudio")), "ready": bool(flags.get("aiDesignStudio") and has_ai),
            "state": "ENABLED" if flags.get("aiDesignStudio") and has_ai else "NEEDS_ASSETS_OR_KEYS",
            "missingKeys": [] if has_ai else ["ai"], "requiredAssets": ["AI_API_KEY", "storage", "content policy approval"],
            "draftPreview": True,
        },
        "salesPhaseCheckoutGateway": {
            "title": "پرداخت و سفارش فروش", "enabled": bool(flags.get("salesPhaseCheckoutGateway")),
            "state": "ENABLED" if flags.get("salesPhaseCheckoutGateway") and has_payment else "NEEDS_ASSETS_OR_KEYS",
            "missingKeys": [] if has_payment else ["payment"],
            "requiredAssets": ["PAYMENT_MERCHANT_KEY", "branch stock feed/API", "shipping contract"],
            "branchStockRequired": True,
        },
        "socialPublishing": {
            "title": "انتشار خودکار شبکه‌های اجتماعی", "enabled": bool(flags.get("socialPublishing")),
            "state": "ENABLED" if flags.get("socialPublishing") and has_social else "NEEDS_ASSETS_OR_KEYS",
            "missingKeys": [] if has_social else ["social"], "requiredAssets": ["SOCIAL_PUBLISH_API_KEY"],
        },
        "humanApprovedCopy": {
            "title": "تولید متن با تأیید انسانی", "enabled": bool(flags.get("aiAssistant") or flags.get("aiSearch")),
            "state": "ENABLED" if has_ai else "NEEDS_ASSETS_OR_KEYS",
            "missingKeys": [] if has_ai else ["ai"], "approvalRequired": True,
        },
        "ethicsReports": {"reports": [], "note": "No fabricated metrics; empty datasets are returned as insufficient data."},
    }


def _mesh_summary() -> dict:
    from .services import load_meshes

    data = load_meshes()
    entries = data.get("products") or []
    return {
        "total": len(entries),
        "withMesh": sum(1 for e in entries if e.get("mesh")),
        "blocked": sum(1 for e in entries if not e.get("mesh")),
        "entries": [{"productId": e.get("productId"), "code": e.get("code"), "meshStatus": e.get("meshStatus") or ("READY" if e.get("mesh") else "BLOCKED_MISSING_3D_MESH")} for e in entries],
    }
