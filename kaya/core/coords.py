"""Pure 4-space coordinate transforms from docs/11 §3.1.

1. VLM [0..1000] <-> physical virtual-desktop pixels (nearest-even integer rounding).
2. Physical virtual-desktop -> Win32 SendInput [0..65535] (explicit floor division).
3. Physical virtual-desktop <-> Qt6 per-monitor DPI v2 logical DIPs.
4. ZoomClick clamped local buffer crop and inverse projection.

Stdlib-only. Keeps kaya/core free of native, UI, device, network, and model imports.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from .schemas import RectPhys

NORM_MAX: int = 1000
WIN32_ABS_SCALE: int = 65536
WIN32_ABS_HALF: int = 32768
WIN32_ABS_MAX: int = 65535
ZOOM_CROP_SIZE: int = 384


def _require_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an int (got {type(value).__name__})")
    return value


def _require_positive_int(value: object, name: str) -> int:
    ivalue = _require_int(value, name)
    if ivalue <= 0:
        raise ValueError(f"{name} must be > 0 (got {ivalue})")
    return ivalue


def _require_norm(value: object, name: str) -> int:
    ivalue = _require_int(value, name)
    if not 0 <= ivalue <= NORM_MAX:
        raise ValueError(f"{name} must be in [0, {NORM_MAX}] (got {ivalue})")
    return ivalue


def _require_positive_rect(rect: object, name: str) -> tuple[int, int, int, int]:
    if not isinstance(rect, RectPhys):
        raise TypeError(f"{name} must be a RectPhys (got {type(rect).__name__})")
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        raise ValueError(
            f"{name} must have positive width and height (got {width}x{height})"
        )
    return (rect.left, rect.top, width, height)


def _require_finite_number(value: object, name: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{name} must be an int or float (got {type(value).__name__})")
    assert isinstance(value, (int, float))
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise ValueError(f"{name} must be finite (got {value!r})")
    return fvalue


def _to_exact_fraction(value: object, name: str) -> Fraction:
    """Convert a finite non-bool int or float into an exact rational without binary drift."""
    if type(value) is int:
        return Fraction(value)
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite (got {value!r})")
        return Fraction(str(value))
    raise ValueError(f"{name} must be an int or float (got {type(value).__name__})")


def _require_nonneg_int(value: object, name: str) -> int:
    ivalue = _require_int(value, name)
    if ivalue < 0:
        raise ValueError(f"{name} must be >= 0 (got {ivalue})")
    return ivalue


def _round_half_to_even_div(numerator: int, denominator: int) -> int:
    """Exact round-half-to-even for non-negative numerator and positive denominator."""
    if numerator < 0 or denominator <= 0:
        raise ValueError("numerator must be >= 0 and denominator must be > 0")
    quotient, remainder = divmod(numerator, denominator)
    doubled = remainder * 2
    if doubled > denominator or (doubled == denominator and (quotient & 1) == 1):
        return quotient + 1
    return quotient


@dataclass(frozen=True, slots=True)
class MonitorGeometry:
    """Physical monitor bounds paired with Qt QScreen logical origin and DPR."""

    rect_phys: RectPhys
    qt_origin_x: int
    qt_origin_y: int
    dpr: float

    def __post_init__(self) -> None:
        _require_positive_rect(self.rect_phys, "rect_phys")
        _require_int(self.qt_origin_x, "qt_origin_x")
        _require_int(self.qt_origin_y, "qt_origin_y")
        dpr = _require_finite_number(self.dpr, "dpr")
        if dpr <= 0.0:
            raise ValueError(f"dpr must be > 0 (got {dpr})")
        object.__setattr__(self, "dpr", dpr)


@dataclass(frozen=True, slots=True)
class ZoomCrop:
    """Clamped ZoomClick crop in both global physical and buffer-local coordinates."""

    crop_rect_phys: RectPhys
    local_left: int
    local_top: int
    local_right: int
    local_bottom: int

    def __post_init__(self) -> None:
        _, _, crop_w, crop_h = _require_positive_rect(self.crop_rect_phys, "crop_rect_phys")
        ll = _require_int(self.local_left, "local_left")
        lt = _require_int(self.local_top, "local_top")
        lr = _require_int(self.local_right, "local_right")
        lb = _require_int(self.local_bottom, "local_bottom")
        if ll < 0 or lt < 0:
            raise ValueError(f"local crop origin must be >= 0 (got {(ll, lt)})")
        if lr - ll != crop_w or lb - lt != crop_h:
            raise ValueError(
                f"local crop extent ({lr - ll}x{lb - lt}) does not match "
                f"crop_rect_phys ({crop_w}x{crop_h})"
            )


def vlm_norm_to_phys(
    x_norm: int, y_norm: int, capture_rect_phys: RectPhys
) -> tuple[int, int]:
    """Project normalized VLM coordinates [0..1000] to physical virtual-desktop pixels."""
    xn = _require_norm(x_norm, "x_norm")
    yn = _require_norm(y_norm, "y_norm")
    cap_left, cap_top, cap_w, cap_h = _require_positive_rect(
        capture_rect_phys, "capture_rect_phys"
    )
    x_phys = cap_left + _round_half_to_even_div(xn * (cap_w - 1), NORM_MAX)
    y_phys = cap_top + _round_half_to_even_div(yn * (cap_h - 1), NORM_MAX)
    return (x_phys, y_phys)


def phys_to_vlm_norm(
    x_phys: int, y_phys: int, capture_rect_phys: RectPhys
) -> tuple[int, int]:
    """Project a physical pixel inside capture_rect_phys to normalized VLM [0..1000]."""
    xp = _require_int(x_phys, "x_phys")
    yp = _require_int(y_phys, "y_phys")
    cap_left, cap_top, cap_w, cap_h = _require_positive_rect(
        capture_rect_phys, "capture_rect_phys"
    )
    if not (cap_left <= xp < cap_left + cap_w and cap_top <= yp < cap_top + cap_h):
        raise ValueError(
            f"point {(xp, yp)} outside half-open capture_rect_phys {capture_rect_phys}"
        )
    x_norm = 0 if cap_w == 1 else _round_half_to_even_div((xp - cap_left) * NORM_MAX, cap_w - 1)
    y_norm = 0 if cap_h == 1 else _round_half_to_even_div((yp - cap_top) * NORM_MAX, cap_h - 1)
    return (x_norm, y_norm)


def phys_to_win32_sendinput(
    x_phys: int, y_phys: int, virtual_desktop_phys: RectPhys
) -> tuple[int, int]:
    """Project physical virtual-desktop pixel to Win32 SendInput [0..65535] via floor division."""
    xp = _require_int(x_phys, "x_phys")
    yp = _require_int(y_phys, "y_phys")
    v_x, v_y, v_w, v_h = _require_positive_rect(
        virtual_desktop_phys, "virtual_desktop_phys"
    )
    if not (v_x <= xp < v_x + v_w and v_y <= yp < v_y + v_h):
        raise ValueError(
            f"point {(xp, yp)} outside half-open virtual_desktop_phys {virtual_desktop_phys}"
        )
    x_win32 = ((xp - v_x) * WIN32_ABS_SCALE + WIN32_ABS_HALF) // v_w
    y_win32 = ((yp - v_y) * WIN32_ABS_SCALE + WIN32_ABS_HALF) // v_h
    return (x_win32, y_win32)


def phys_to_qt_logical(
    x_phys: int, y_phys: int, monitor: MonitorGeometry
) -> tuple[float, float]:
    """Convert physical virtual-desktop coordinates to Qt6 per-monitor logical DIPs."""
    xp = _require_int(x_phys, "x_phys")
    yp = _require_int(y_phys, "y_phys")
    if not isinstance(monitor, MonitorGeometry):
        raise TypeError("monitor must be a MonitorGeometry")
    x_qt = monitor.qt_origin_x + (xp - monitor.rect_phys.left) / monitor.dpr
    y_qt = monitor.qt_origin_y + (yp - monitor.rect_phys.top) / monitor.dpr
    return (x_qt, y_qt)


@dataclass(frozen=True, slots=True)
class LetterboxTransform:
    """Resize and letterbox padding mapping between a source content frame and canvas."""

    content_w: int
    content_h: int
    scaled_w: int
    scaled_h: int
    pad_left: int = 0
    pad_top: int = 0
    pad_right: int = 0
    pad_bottom: int = 0

    def __post_init__(self) -> None:
        _require_positive_int(self.content_w, "content_w")
        _require_positive_int(self.content_h, "content_h")
        _require_positive_int(self.scaled_w, "scaled_w")
        _require_positive_int(self.scaled_h, "scaled_h")
        _require_nonneg_int(self.pad_left, "pad_left")
        _require_nonneg_int(self.pad_top, "pad_top")
        _require_nonneg_int(self.pad_right, "pad_right")
        _require_nonneg_int(self.pad_bottom, "pad_bottom")

    @property
    def canvas_w(self) -> int:
        return self.pad_left + self.scaled_w + self.pad_right

    @property
    def canvas_h(self) -> int:
        return self.pad_top + self.scaled_h + self.pad_bottom


@dataclass(frozen=True, slots=True)
class MonitorOverlaySlice:
    """One per-monitor physical intersection and its Qt logical (x, y, w, h) rect."""

    monitor: MonitorGeometry
    rect_phys: RectPhys
    qt_x: float
    qt_y: float
    qt_w: float
    qt_h: float

    def __post_init__(self) -> None:
        if not isinstance(self.monitor, MonitorGeometry):
            raise TypeError("monitor must be a MonitorGeometry")
        _require_positive_rect(self.rect_phys, "rect_phys")
        _require_finite_number(self.qt_x, "qt_x")
        _require_finite_number(self.qt_y, "qt_y")
        qw = _require_finite_number(self.qt_w, "qt_w")
        qh = _require_finite_number(self.qt_h, "qt_h")
        if qw <= 0.0 or qh <= 0.0:
            raise ValueError(f"logical overlay extent must be > 0 (got {qw}x{qh})")


def derive_content_rect_phys(
    *,
    dwm_bounds_phys: RectPhys,
    frame_origin_phys: tuple[int, int],
    frame_w: int,
    frame_h: int,
    max_edge_delta_px: int = 0,
) -> RectPhys:
    """Derive actual content RectPhys from captured frame and cross-check DWM bounds."""
    dwm_l, dwm_t, dwm_w, dwm_h = _require_positive_rect(dwm_bounds_phys, "dwm_bounds_phys")
    dwm_r = dwm_l + dwm_w
    dwm_b = dwm_t + dwm_h
    if type(frame_origin_phys) is not tuple or len(frame_origin_phys) != 2:
        raise ValueError("frame_origin_phys must be a 2-tuple of ints")
    ox = _require_int(frame_origin_phys[0], "frame_origin_phys[0]")
    oy = _require_int(frame_origin_phys[1], "frame_origin_phys[1]")
    fw = _require_positive_int(frame_w, "frame_w")
    fh = _require_positive_int(frame_h, "frame_h")
    tol = _require_nonneg_int(max_edge_delta_px, "max_edge_delta_px")

    content = RectPhys(ox, oy, ox + fw, oy + fh)
    if (
        abs(content.left - dwm_l) > tol
        or abs(content.top - dwm_t) > tol
        or abs(content.right - dwm_r) > tol
        or abs(content.bottom - dwm_b) > tol
    ):
        raise ValueError(
            f"captured frame {content} mismatches DWM bounds {dwm_bounds_phys} "
            f"(max_edge_delta_px={tol})"
        )
    if min(content.right, dwm_r) <= max(content.left, dwm_l) or min(
        content.bottom, dwm_b
    ) <= max(content.top, dwm_t):
        raise ValueError(f"captured frame {content} does not intersect DWM bounds")
    return content


def unletterbox_to_content(
    x_canvas: float, y_canvas: float, transform: LetterboxTransform
) -> tuple[int, int]:
    """Undo letterbox padding and resize/OCR scaling to content-local integer pixels.

    Rejects points outside the canvas or inside letterbox padding margins.
    Uses exact rational pixel-center round-half-to-even mapping.
    """
    if not isinstance(transform, LetterboxTransform):
        raise TypeError("transform must be a LetterboxTransform")
    fx = _to_exact_fraction(x_canvas, "x_canvas")
    fy = _to_exact_fraction(y_canvas, "y_canvas")
    if not (0 <= fx < transform.canvas_w and 0 <= fy < transform.canvas_h):
        raise ValueError(
            f"point {(x_canvas, y_canvas)} outside canvas "
            f"{transform.canvas_w}x{transform.canvas_h}"
        )
    if not (
        transform.pad_left <= fx < transform.pad_left + transform.scaled_w
        and transform.pad_top <= fy < transform.pad_top + transform.scaled_h
    ):
        raise ValueError(f"point {(x_canvas, y_canvas)} lies inside letterbox padding")

    sx = fx - transform.pad_left
    sy = fy - transform.pad_top
    half = Fraction(1, 2)
    cx = round((sx + half) * Fraction(transform.content_w, transform.scaled_w) - half)
    cy = round((sy + half) * Fraction(transform.content_h, transform.scaled_h) - half)
    cx = min(max(cx, 0), transform.content_w - 1)
    cy = min(max(cy, 0), transform.content_h - 1)
    return (cx, cy)


def unletterbox_to_phys(
    x_canvas: float,
    y_canvas: float,
    transform: LetterboxTransform,
    capture_rect_phys: RectPhys,
) -> tuple[int, int]:
    """Undo letterbox/resize scaling and offset into physical virtual-desktop space."""
    cap_left, cap_top, cap_w, cap_h = _require_positive_rect(
        capture_rect_phys, "capture_rect_phys"
    )
    if not isinstance(transform, LetterboxTransform):
        raise TypeError("transform must be a LetterboxTransform")
    if cap_w != transform.content_w or cap_h != transform.content_h:
        raise ValueError(
            f"capture_rect_phys extent ({cap_w}x{cap_h}) does not match "
            f"transform content extent ({transform.content_w}x{transform.content_h})"
        )
    cx, cy = unletterbox_to_content(x_canvas, y_canvas, transform)
    return (cap_left + cx, cap_top + cy)


def qt_logical_to_phys(
    x_qt: float, y_qt: float, monitor: MonitorGeometry
) -> tuple[int, int]:
    """Convert Qt6 per-monitor logical DIPs back to physical pixels via exact Fraction."""
    fx = _to_exact_fraction(x_qt, "x_qt")
    fy = _to_exact_fraction(y_qt, "y_qt")
    if not isinstance(monitor, MonitorGeometry):
        raise TypeError("monitor must be a MonitorGeometry")
    f_dpr = _to_exact_fraction(monitor.dpr, "dpr")
    x_phys = monitor.rect_phys.left + round((fx - monitor.qt_origin_x) * f_dpr)
    y_phys = monitor.rect_phys.top + round((fy - monitor.qt_origin_y) * f_dpr)
    return (x_phys, y_phys)


def split_rect_across_monitors(
    rect_phys: RectPhys, monitors: Sequence[MonitorGeometry]
) -> tuple[MonitorOverlaySlice, ...]:
    """Split a physical rectangle across per-monitor bounds into Qt logical slices."""
    r_left, r_top, r_w, r_h = _require_positive_rect(rect_phys, "rect_phys")
    r_right = r_left + r_w
    r_bottom = r_top + r_h
    if not monitors:
        raise ValueError("monitors must not be empty")

    slices: list[MonitorOverlaySlice] = []
    for monitor in monitors:
        if not isinstance(monitor, MonitorGeometry):
            raise TypeError("monitors entries must be MonitorGeometry")
        m_rect = monitor.rect_phys
        inter_l = max(r_left, m_rect.left)
        inter_t = max(r_top, m_rect.top)
        inter_r = min(r_right, m_rect.right)
        inter_b = min(r_bottom, m_rect.bottom)
        if inter_r > inter_l and inter_b > inter_t:
            sub = RectPhys(inter_l, inter_t, inter_r, inter_b)
            qt_x, qt_y = phys_to_qt_logical(inter_l, inter_t, monitor)
            slices.append(
                MonitorOverlaySlice(
                    monitor=monitor,
                    rect_phys=sub,
                    qt_x=qt_x,
                    qt_y=qt_y,
                    qt_w=sub.width / monitor.dpr,
                    qt_h=sub.height / monitor.dpr,
                )
            )
    if not slices:
        raise ValueError(f"rect_phys {rect_phys} does not intersect any monitor bounds")
    return tuple(slices)


def select_monitor_for_point(
    x_phys: int, y_phys: int, monitors: Sequence[MonitorGeometry]
) -> MonitorGeometry:
    """Select the monitor whose half-open physical bounds contain (x_phys, y_phys)."""
    xp = _require_int(x_phys, "x_phys")
    yp = _require_int(y_phys, "y_phys")
    if not monitors:
        raise ValueError("monitors must not be empty")
    for monitor in monitors:
        if not isinstance(monitor, MonitorGeometry):
            raise TypeError("monitors entries must be MonitorGeometry")
        rect = monitor.rect_phys
        if rect.left <= xp < rect.right and rect.top <= yp < rect.bottom:
            return monitor
    raise ValueError(f"point {(xp, yp)} does not fall inside any monitor bounds")


def compute_zoom_crop(
    x_phys: int,
    y_phys: int,
    capture_rect_phys: RectPhys,
    buf_w: int,
    buf_h: int,
    *,
    crop_size: int = ZOOM_CROP_SIZE,
) -> ZoomCrop:
    """Compute a clamped ZoomClick crop and buffer-local slice indices."""
    xp = _require_int(x_phys, "x_phys")
    yp = _require_int(y_phys, "y_phys")
    cap_left, cap_top, cap_w, cap_h = _require_positive_rect(
        capture_rect_phys, "capture_rect_phys"
    )
    bw = _require_positive_int(buf_w, "buf_w")
    bh = _require_positive_int(buf_h, "buf_h")
    cs = _require_positive_int(crop_size, "crop_size")

    eff_w = min(cap_w, bw)
    eff_h = min(cap_h, bh)
    if not (cap_left <= xp < cap_left + eff_w and cap_top <= yp < cap_top + eff_h):
        raise ValueError(
            f"point {(xp, yp)} outside effective captured region "
            f"[{cap_left}, {cap_left + eff_w}) x [{cap_top}, {cap_top + eff_h})"
        )

    crop_w = min(cs, eff_w)
    crop_h = min(cs, eff_h)
    crop_l = min(max(xp - crop_w // 2, cap_left), cap_left + eff_w - crop_w)
    crop_t = min(max(yp - crop_h // 2, cap_top), cap_top + eff_h - crop_h)
    local_l = crop_l - cap_left
    local_t = crop_t - cap_top

    return ZoomCrop(
        crop_rect_phys=RectPhys(crop_l, crop_t, crop_l + crop_w, crop_t + crop_h),
        local_left=local_l,
        local_top=local_t,
        local_right=local_l + crop_w,
        local_bottom=local_t + crop_h,
    )


def zoom_local_to_phys(x_local: int, y_local: int, crop: ZoomCrop) -> tuple[int, int]:
    """Project refined crop-local [0..1000] coordinates back to physical desktop space."""
    if not isinstance(crop, ZoomCrop):
        raise TypeError("crop must be a ZoomCrop")
    return vlm_norm_to_phys(x_local, y_local, crop.crop_rect_phys)
