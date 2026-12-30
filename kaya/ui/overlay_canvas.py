"""Passive per-monitor Guide overlay controller and guarded PySide6 window (Subsystem 7).

Implements docs/11 Subsystem 7, AC-15, and AC-25:
- Renders 0 pixels (hidden) when idle, halted, or suspended during games/fullscreen video.
- Splits physical Guide highlight rectangles across mixed-DPI monitors (including
  negative-origin secondary displays) using kaya.core.coords.split_rect_across_monitors.
- Quiet 2 px outline that retires immediately on user click, observation change, or halt.
- High-contrast and reduced-motion accessibility flags.
- Per-HWND WDA_EXCLUDEFROMCAPTURE read-back verification (suspends capture on failure)
  and signed 16-bit WM_NCHITTEST decoding via kaya.platform_win32.
- Pure OverlayController is stdlib-only at module top; PySide6 is imported lazily.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from kaya.core.coords import (
    MonitorGeometry,
    MonitorOverlaySlice,
    split_rect_across_monitors,
)
from kaya.core.schemas import ExecutionMode, HudViewModel, RuntimeState
from kaya.platform_win32 import (
    WDA_EXCLUDEFROMCAPTURE,
    decode_wm_nchittest_lparam,
    set_and_verify_display_affinity,
)
from kaya.safety.sanitizer import validate_guide_mark_label

DEFAULT_GUIDE_BORDER_PX: int = 2
HTTRANSPARENT: int = -1


@dataclass(frozen=True, slots=True)
class OverlayStyle:
    """Visual accessibility settings for the passive Guide outline."""

    border_px: int = DEFAULT_GUIDE_BORDER_PX
    high_contrast: bool = False
    reduced_motion: bool = False

    def __post_init__(self) -> None:
        if type(self.border_px) is not int or not (1 <= self.border_px <= 8):
            raise ValueError("border_px must be an int in 1..8")
        if type(self.high_contrast) is not bool:
            raise TypeError("high_contrast must be a bool")
        if type(self.reduced_motion) is not bool:
            raise TypeError("reduced_motion must be a bool")


@dataclass(frozen=True, slots=True)
class OverlayRenderState:
    """Immutable render snapshot produced by OverlayController."""

    visible: bool
    slices: tuple[MonitorOverlaySlice, ...]
    label: str
    target_ref: str | None
    style: OverlayStyle
    affinity_verified: bool


class DisplayAffinityVerifier(Protocol):
    """Verifies that an overlay or pill HWND has WDA_EXCLUDEFROMCAPTURE read-back active."""

    def verify_hwnd_excluded(self, hwnd: int) -> bool: ...


class Win32DisplayAffinityVerifier:
    """Default Windows verifier calling SetWindowDisplayAffinity + GetWindowDisplayAffinity."""

    def verify_hwnd_excluded(self, hwnd: int) -> bool:
        return set_and_verify_display_affinity(hwnd, WDA_EXCLUDEFROMCAPTURE)


class OverlayController:
    """Pure per-monitor Guide overlay state controller (testable under python -B -S)."""

    def __init__(
        self,
        *,
        affinity_verifier: DisplayAffinityVerifier | None = None,
        style: OverlayStyle | None = None,
    ) -> None:
        self._verifier: DisplayAffinityVerifier = (
            Win32DisplayAffinityVerifier() if affinity_verifier is None else affinity_verifier
        )
        self._style = OverlayStyle() if style is None else style
        self._state = OverlayRenderState(
            visible=False,
            slices=(),
            label="",
            target_ref=None,
            style=self._style,
            affinity_verified=False,
        )

    @property
    def state(self) -> OverlayRenderState:
        return self._state

    def apply_hud_view(
        self,
        view: HudViewModel,
        *,
        monitors: Sequence[MonitorGeometry],
    ) -> OverlayRenderState:
        """Translate a HudViewModel into per-monitor Qt logical slices (0 px when idle/halted)."""
        if not isinstance(view, HudViewModel):
            raise TypeError("view must be a HudViewModel")

        if (
            view.state
            in (
                RuntimeState.IDLE,
                RuntimeState.HALTED,
                RuntimeState.SUSPENDED_GAME,
            )
            or view.mode is not ExecutionMode.GUIDE
            or view.state is not RuntimeState.GUIDE_WAIT_CLICK
            or view.highlight_rect_phys is None
        ):
            self._state = OverlayRenderState(
                visible=False,
                slices=(),
                label="",
                target_ref=None,
                style=self._style,
                affinity_verified=self._state.affinity_verified,
            )
            return self._state

        try:
            slices = split_rect_across_monitors(view.highlight_rect_phys, monitors)
        except ValueError:
            self._state = OverlayRenderState(
                visible=False,
                slices=(),
                label="",
                target_ref=None,
                style=self._style,
                affinity_verified=self._state.affinity_verified,
            )
            return self._state

        raw_label = view.highlight_label or view.message or ""
        label = ""
        if raw_label.strip():
            try:
                label = validate_guide_mark_label(raw_label)
            except ValueError:
                self._state = OverlayRenderState(
                    visible=False,
                    slices=(),
                    label="",
                    target_ref=None,
                    style=self._style,
                    affinity_verified=self._state.affinity_verified,
                )
                return self._state

        self._state = OverlayRenderState(
            visible=True,
            slices=slices,
            label=label,
            target_ref=view.target_ref,
            style=self._style,
            affinity_verified=self._state.affinity_verified,
        )
        return self._state

    def on_user_click(self) -> OverlayRenderState:
        """Immediately retire the active Guide highlight upon user interaction."""
        self._state = OverlayRenderState(
            visible=False,
            slices=(),
            label="",
            target_ref=None,
            style=self._style,
            affinity_verified=self._state.affinity_verified,
        )
        return self._state

    def verify_capture_exclusion(self, hwnds: Sequence[int]) -> bool:
        """Set and read back WDA_EXCLUDEFROMCAPTURE across all overlay HWNDs."""
        if not hwnds:
            ok = False
        else:
            ok = all(self._verifier.verify_hwnd_excluded(h) for h in hwnds)
        self._state = OverlayRenderState(
            visible=self._state.visible,
            slices=self._state.slices,
            label=self._state.label,
            target_ref=self._state.target_ref,
            style=self._style,
            affinity_verified=ok,
        )
        return ok

    def invalidate_on_display_change(self) -> OverlayRenderState:
        """Hide overlay and require fresh affinity + geometry verification after DPI/display change."""
        self._state = OverlayRenderState(
            visible=False,
            slices=(),
            label="",
            target_ref=None,
            style=self._style,
            affinity_verified=False,
        )
        return self._state

    def decode_hit_test(self, lparam: int) -> tuple[int, int]:
        """Decode signed 16-bit WM_NCHITTEST virtual-desktop coordinates."""
        return decode_wm_nchittest_lparam(lparam)


def compute_overlay_slice_geometries(
    state: OverlayRenderState,
) -> tuple[tuple[int, int, int, int], ...]:
    """Return rounded Qt logical (x, y, w, h) tuples for every active MonitorOverlaySlice."""
    if not state.visible or not state.slices:
        return ()
    return tuple(
        (round(sl.qt_x), round(sl.qt_y), max(2, round(sl.qt_w)), max(2, round(sl.qt_h)))
        for sl in state.slices
    )


def create_overlay_canvas_window(controller: OverlayController) -> object:
    """Instantiate a passive non-activating click-through PySide6 overlay window (lazy PySide6)."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen
    from PySide6.QtWidgets import QWidget

    class _OverlayCanvasWindow(QWidget):
        def __init__(self) -> None:
            super().__init__(
                None,
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
                | Qt.WindowType.WindowTransparentForInput
                | Qt.WindowType.WindowDoesNotAcceptFocus,
            )
            self._controller = controller
            self._extra_windows: list[_OverlayCanvasWindow] = []
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.setAccessibleName("KAYA Guide Overlay")
            self._apply_win32_ex_style()

        def _apply_win32_ex_style(self) -> bool:
            if sys.platform != "win32":
                return True
            import ctypes
            from ctypes import wintypes

            hwnd = int(self.winId())
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.SetWindowLongPtrW.argtypes = [
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_ssize_t,
            ]
            user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            gwl_exstyle = -20
            ex_flags = 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080
            cur = int(user32.GetWindowLongPtrW(hwnd, gwl_exstyle))
            user32.SetWindowLongPtrW(hwnd, gwl_exstyle, cur | ex_flags)
            return self._controller.verify_capture_exclusion((hwnd,))

        def sync_render(self) -> None:
            st = self._controller.state
            geoms = compute_overlay_slice_geometries(st)
            if not geoms:
                self.hide()
                for extra in self._extra_windows:
                    extra.hide()
                return
            x, y, w, h = geoms[0]
            self.setGeometry(x, y, w, h)
            self.show()
            all_hwnds: list[int] = [int(self.winId())]
            ok = self._apply_win32_ex_style()
            # Sync additional per-monitor passive overlay windows for cross-monitor spans.
            while len(self._extra_windows) < len(geoms) - 1:
                self._extra_windows.append(_OverlayCanvasWindow())
            for idx, extra in enumerate(self._extra_windows):
                if idx + 1 < len(geoms):
                    ex, ey, ew, eh = geoms[idx + 1]
                    extra.setGeometry(ex, ey, ew, eh)
                    extra.show()
                    all_hwnds.append(int(extra.winId()))
                    ok = ok and extra._apply_win32_ex_style()
                    extra.update()
                else:
                    extra.hide()
            if not ok or not self._controller.verify_capture_exclusion(all_hwnds):
                self.hide()
                for extra in self._extra_windows:
                    extra.hide()
                return
            self.update()

        def nativeEvent(self, event_type: object, message: object) -> tuple[bool, int]:
            if sys.platform == "win32":
                import ctypes
                from ctypes import wintypes

                class _WinMsg(ctypes.Structure):
                    _fields_ = [
                        ("hwnd", wintypes.HWND),
                        ("message", wintypes.UINT),
                        ("wParam", wintypes.WPARAM),
                        ("lParam", wintypes.LPARAM),
                    ]

                try:
                    addr = int(message)  # type: ignore[call-overload]
                    msg = _WinMsg.from_address(addr)
                    if msg.message == 0x0084:  # WM_NCHITTEST
                        _ = self._controller.decode_hit_test(int(msg.lParam))
                        return (True, HTTRANSPARENT)
                    if msg.message == 0x02E0:  # WM_DPICHANGED
                        self._controller.invalidate_on_display_change()
                        self.hide()
                except (TypeError, ValueError, OSError):
                    return super().nativeEvent(event_type, message)  # type: ignore[arg-type,return-value]
            return super().nativeEvent(event_type, message)  # type: ignore[arg-type,return-value]

        def paintEvent(self, event: QPaintEvent) -> None:
            _ = event
            st = self._controller.state
            if not st.visible:
                return
            painter = QPainter(self)
            color = QColor(255, 215, 0) if st.style.high_contrast else QColor(56, 189, 248)
            pen = QPen(color, st.style.border_px)
            painter.setPen(pen)
            painter.drawRect(1, 1, max(1, self.width() - 2), max(1, self.height() - 2))
            painter.end()

    return _OverlayCanvasWindow()
