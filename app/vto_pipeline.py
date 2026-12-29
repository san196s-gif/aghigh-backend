"""Python compute layer for virtual try-on.

This module does the server-side image compute only: skin/limb mask, anchor estimate, and a
two-pass depth-masked bangle composite. It never claims production realism when calibration
assets (depth map, per-SKU mesh, anatomical landmarks) are absent: every result carries
renderMode=SYNTHETIC_FALLBACK and calibrationStatus=NEEDS_CALIBRATION_ASSETS.

Browser rendering (Three.js + PBR + depth/occlusion passes) lives in src/vto-lab and is
separate from this Python compute layer.
"""
from __future__ import annotations

import base64
import math
from typing import Any

import cv2
import numpy as np

RENDER_MODE = "SYNTHETIC_FALLBACK"
CALIBRATION_STATUS = "NEEDS_CALIBRATION_ASSETS"
MESH_STATUS = "BLOCKED_MISSING_3D_MESH"
OCCLUSION_MODE = "two_pass_depth_masked"


def _hex_to_bgr(color: str) -> tuple[int, int, int]:
    color = (color or "#d4af37").lstrip("#")
    if len(color) != 6:
        color = "d4af37"
    r, g, b = int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)
    return (b, g, r)


def _skin_mask(image_bgr: np.ndarray) -> np.ndarray:
    ycrcb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2YCrCb)
    lower = np.array([0, 133, 77], dtype=np.uint8)
    upper = np.array([255, 180, 135], dtype=np.uint8)
    mask = cv2.inRange(ycrcb, lower, upper)
    kernel = np.ones((5, 5), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    return mask


def _largest_component(mask: np.ndarray) -> tuple[np.ndarray, tuple[int, int, int, int] | None]:
    num, labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if num <= 1:
        return np.zeros_like(mask), None
    idx = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    comp = np.where(labels == idx, 255, 0).astype(np.uint8)
    x, y, w, h, area = stats[idx]
    if area < 0.01 * mask.shape[0] * mask.shape[1]:
        return np.zeros_like(mask), None
    return comp, (int(x), int(y), int(w), int(h))


def _lighting_tint(image_bgr: np.ndarray, kelvin: float) -> np.ndarray:
    """Warm/cool color-temperature shift applied to limb pixels, clamped to a small range."""
    k = max(2500.0, min(9000.0, float(kelvin or 5500.0)))
    t = (k - 5500.0) / 3500.0  # -0.86 .. +1.0
    b, g, r = cv2.split(image_bgr.astype(np.float32))
    r *= 1.0 + 0.08 * t
    b *= 1.0 - 0.08 * t
    out = cv2.merge([np.clip(b, 0, 255), np.clip(g, 0, 255), np.clip(r, 0, 255)])
    return out.astype(np.uint8)


def render_bangle_tryon(image_bytes: bytes, params: dict[str, Any] | None = None) -> dict[str, Any]:
    params = params or {}
    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None:
        return {"ok": False, "code": "UNREADABLE_IMAGE", "message": "تصویر قابل خواندن نیست."}

    h, w = image.shape[:2]
    skin = _skin_mask(image)
    component, bbox = _largest_component(skin)
    anchor_source = "skin_component"

    anchor = params.get("anchor")
    if isinstance(anchor, dict) and anchor.get("x") is not None and anchor.get("y") is not None:
        cx = int(max(0, min(w - 1, float(anchor["x"]) * w if float(anchor["x"]) <= 1 else float(anchor["x"]))))
        cy = int(max(0, min(h - 1, float(anchor["y"]) * h if float(anchor["y"]) <= 1 else float(anchor["y"]))))
        anchor_source = "manual_anchor"
    elif bbox is not None:
        bx, by, bw, bh = bbox
        cx, cy = bx + bw // 2, by + bh // 2
    else:
        cx, cy = w // 2, h // 2
        anchor_source = "fallback_center"
        component = np.zeros_like(skin)

    limb_mask = component > 0

    # anatomy width estimate from local component column thickness; fallback fraction of image width
    if bbox is not None:
        bx, by, bw, bh = bbox
        local = limb_mask[max(0, cy - bh // 6): min(h, cy + bh // 6), :]
        col_thickness = float(local.sum(axis=1).max()) if local.size else float(bw)
        anatomy_width_px = max(20.0, col_thickness) if col_thickness < w * 0.95 else max(20.0, float(w) * 0.34)
    else:
        anatomy_width_px = float(w) * 0.34

    zoom = max(0.4, min(3.0, float(params.get("zoom") or 1.0)))
    rotation_deg = float(params.get("rotationDeg") or params.get("rotation_deg") or -14.0)
    hand_angle_deg = float(params.get("handAngleDeg") or params.get("hand_angle_deg") or 0.0)
    radius_px = float(params.get("radiusPx") or params.get("radius_px") or anatomy_width_px * 0.62) * zoom
    radius_px = max(12.0, min(radius_px, max(w, h) * 0.6))
    ry = radius_px * 0.52
    tube = max(2.5, radius_px * 0.12)
    color_bgr = _hex_to_bgr(str(params.get("color") or params.get("metalColor") or "#d4af37"))
    kelvin = float(params.get("lightingK") or params.get("colorTemperatureK") or 5500.0)

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dx = (xx - cx) / radius_px
    dy = (yy - cy) / ry
    rr = np.sqrt(dx * dx + dy * dy)
    band = tube / radius_px
    ring = (np.abs(rr - 1.0) <= band).astype(np.float32)

    # depth-based shading: front lower arc catches light, back upper arc is darker
    nx = np.clip(dx, -1, 1)
    ny = np.clip(dy, -1, 1)
    nz = np.sqrt(np.clip(1.0 - nx * nx * 0.6 - ny * ny * 0.6, 0.0, 1.0))
    light = np.clip(-0.35 * nx + -0.45 * ny + 0.82 * nz, 0.0, 1.0)
    rim = np.clip(1.0 - np.abs(rr - 1.0) / band, 0.0, 1.0)
    shade = 0.35 + 0.65 * light * rim

    tint = _lighting_tint(image, kelvin)
    # Apply color temperature only to limb pixels to emulate lighting match.
    working = tint.copy()
    working[~limb_mask] = image[~limb_mask]

    composite = working.copy()
    ring_color = np.zeros_like(working, dtype=np.float32)
    ring_color[:, :] = color_bgr
    shaded = np.clip(ring_color * shade[..., None], 0, 255).astype(np.uint8)

    back = (ring > 0) & (ny <= 0) & (~limb_mask)
    back_occluded = (ring > 0) & (ny <= 0) & limb_mask
    front = (ring > 0) & (ny > 0)

    composite[back] = shaded[back]
    composite[front] = shaded[front]

    # soft contact shadow under the front arc on the wrist
    shadow = (ring > 0) & (ny > 0.15) & limb_mask
    composite[shadow] = np.clip(composite[shadow].astype(np.float32) * 0.90, 0, 255).astype(np.uint8)
    composite[front] = shaded[front]

    mask_vis = np.zeros((h, w), dtype=np.uint8)
    mask_vis[back | front] = 255

    ok_c, comp_png = cv2.imencode(".png", composite)
    ok_m, mask_png = cv2.imencode(".png", mask_vis)
    if not (ok_c and ok_m):
        return {"ok": False, "code": "ENCODE_FAILED", "message": "خروجی تصویر ساخته نشد."}

    return {
        "ok": True,
        "compositePng": comp_png.tobytes(),
        "maskPng": mask_png.tobytes(),
        "meta": {
            "renderMode": RENDER_MODE,
            "calibrationStatus": CALIBRATION_STATUS,
            "meshStatus": MESH_STATUS,
            "occlusionMode": OCCLUSION_MODE,
            "landmarkSource": anchor_source,
            "anchor": {"x": cx, "y": cy},
            "radiusPx": round(radius_px, 2),
            "rotationDeg": rotation_deg,
            "handAngleDeg": hand_angle_deg,
            "lightingK": kelvin,
            "imageWidth": w,
            "imageHeight": h,
            "frontVisiblePixels": int(front.sum()),
            "backOccludedPixels": int(back_occluded.sum()),
            "backVisiblePixels": int(back.sum()),
            "twoPassOrder": ["back_arc", "limb_occlusion_mask", "front_arc"],
            "note": "Python compute output is synthetic fallback until real depth/mesh calibration assets exist.",
        },
    }


def result_to_base64(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "compositePngBase64": base64.b64encode(result["compositePng"]).decode("ascii"),
        "maskPngBase64": base64.b64encode(result["maskPng"]).decode("ascii"),
    }
