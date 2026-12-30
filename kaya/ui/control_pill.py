"""Ambient tray-first ControlPill controller and stationary trusted Approval Card (AC-05, T5).

Implements docs/11 Subsystem 7:
- 0 pixels on screen when idle (lives in Windows System Tray).
- Non-activating bottom-right micro-sliver (260x48 trial layout) when summoned; auto-fades
  back to hidden after completion and archives unread messages to the tray.
- Silent during fullscreen video / games (SUSPENDED_GAME).
- Stationary bottom-right Approval Card (420x160 trial layout, never moved under cursor)
  binding mouse press+release and keyboard approval strictly to one fresh request:
  - Press MUST begin AFTER displayed_at_ms on the active card.
  - Release MUST occur inside the same button before expires_at_ms without intervening focus loss.
  - Guide clicks NEVER serve as approval.
  - Single consumption; STOP/denial/expiry/replacement immediately collapse and invalidate.
"""

from __future__ import annotations

import sys
from collections import deque
from dataclasses import dataclass
from enum import StrEnum

from kaya.core.coords import MonitorGeometry
from kaya.core.schemas import HudViewModel, RuntimeState
from kaya.safety.ledger import ApprovalRequest, ValidityKey
from kaya.safety.sanitizer import sanitize_untrusted_text
from kaya.ui.overlay_canvas import DisplayAffinityVerifier, Win32DisplayAffinityVerifier

MICRO_SLIVER_WIDTH_QT: float = 260.0
MICRO_SLIVER_HEIGHT_QT: float = 48.0
APPROVAL_CARD_WIDTH_QT: float = 420.0
APPROVAL_CARD_HEIGHT_QT: float = 160.0
BOTTOM_RIGHT_MARGIN_QT: float = 16.0
DEFAULT_AUTO_FADE_MS: int = 4000
MAX_UNREAD_TRAY_ITEMS: int = 32


class PillVisibility(StrEnum):
    HIDDEN_TRAY = "hidden_tray"
    MICRO_SLIVER = "micro_sliver"
    APPROVAL_CARD = "approval_card"


@dataclass(frozen=True, slots=True)
class ApprovalCardModel:
    """Stationary trusted approval card payload displayed in bottom-right corner."""

    request_id: str
    action_digest: str
    validity_key: ValidityKey
    source: str
    effect_summary: str
    payload_preview: str
    recipient: str
    scope_summary: str
    expires_at_ms: int
    displayed_at_ms: int
    min_evidence_seq: int
    anchor_rect_qt: tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class ApprovalDecisionEvent:
    """Single-use human decision bound to one displayed ApprovalCardModel."""

    request_id: str
    action_digest: str
    validity_key: ValidityKey
    approved: bool
    channel: str  # "mouse" | "keyboard"
    decided_at_ms: int
    evidence_seq: int


def _compute_bottom_right_anchor(
    monitor: MonitorGeometry, *, width_qt: float, height_qt: float
) -> tuple[float, float, float, float]:
    logical_w = monitor.rect_phys.width / monitor.dpr
    logical_h = monitor.rect_phys.height / monitor.dpr
    x = monitor.qt_origin_x + max(0.0, logical_w - width_qt - BOTTOM_RIGHT_MARGIN_QT)
    y = monitor.qt_origin_y + max(0.0, logical_h - height_qt - BOTTOM_RIGHT_MARGIN_QT)
    return (x, y, width_qt, height_qt)


class ControlPillController:
    """Pure state machine for ambient tray-first micro-sliver and stationary approval card."""

    def __init__(
        self,
        *,
        affinity_verifier: DisplayAffinityVerifier | None = None,
        auto_fade_ms: int = DEFAULT_AUTO_FADE_MS,
    ) -> None:
        if type(auto_fade_ms) is not int or auto_fade_ms <= 0:
            raise ValueError("auto_fade_ms must be a positive int")
        self._verifier: DisplayAffinityVerifier = (
            Win32DisplayAffinityVerifier() if affinity_verifier is None else affinity_verifier
        )
        self._auto_fade_ms = auto_fade_ms
        self._visibility: PillVisibility = PillVisibility.HIDDEN_TRAY
        self._caption: str = ""
        self._shown_at_ms: int | None = None
        self._active_card: ApprovalCardModel | None = None
        self._press_started_at_ms: int | None = None
        self._press_target: str | None = None  # "approve" | "deny"
        self._press_request_id: str | None = None
        self._mouse_seq: int = 0
        self._last_keyboard_seq: int = 0
        self._consumed_requests: set[str] = set()
        self._unread_tray: deque[str] = deque(maxlen=MAX_UNREAD_TRAY_ITEMS)
        self._affinity_verified: bool = False
        self._stop_requested_count: int = 0

    @property
    def visibility(self) -> PillVisibility:
        return self._visibility

    @property
    def caption(self) -> str:
        return self._caption

    @property
    def active_card(self) -> ApprovalCardModel | None:
        return self._active_card

    @property
    def affinity_verified(self) -> bool:
        return self._affinity_verified

    @property
    def unread_tray_items(self) -> tuple[str, ...]:
        return tuple(self._unread_tray)

    @property
    def stop_requested_count(self) -> int:
        return self._stop_requested_count

    def _clear_press(self) -> None:
        self._press_started_at_ms = None
        self._press_target = None
        self._press_request_id = None

    def _collapse_card(self) -> None:
        self._active_card = None
        self._clear_press()
        self._visibility = PillVisibility.HIDDEN_TRAY

    def apply_hud_view(self, view: HudViewModel, *, now_ms: int) -> PillVisibility:
        """Update ambient micro-sliver visibility from HudViewModel (silent in games/idle)."""
        if not isinstance(view, HudViewModel):
            raise TypeError("view must be a HudViewModel")
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("now_ms must be a non-negative int")

        if view.state in (RuntimeState.SUSPENDED_GAME, RuntimeState.HALTED):
            self._collapse_card()
            self._caption = ""
            self._shown_at_ms = None
            return self._visibility

        if view.state is RuntimeState.IDLE and not view.message.strip():
            if self._active_card is None:
                self._visibility = PillVisibility.HIDDEN_TRAY
                self._caption = ""
                self._shown_at_ms = None
            return self._visibility

        if self._active_card is not None:
            return self._visibility

        msg = sanitize_untrusted_text(view.message).display.strip()
        if msg:
            self._caption = msg
            self._shown_at_ms = now_ms
            self._visibility = PillVisibility.MICRO_SLIVER
        else:
            self._caption = ""
            self._shown_at_ms = None
            self._visibility = PillVisibility.HIDDEN_TRAY
        return self._visibility

    def tick_auto_fade(self, *, now_ms: int) -> PillVisibility:
        """Auto-fade micro-sliver back to invisible tray after completion and archive unread text."""
        if (
            self._visibility is PillVisibility.MICRO_SLIVER
            and self._shown_at_ms is not None
            and (now_ms - self._shown_at_ms) >= self._auto_fade_ms
        ):
            if self._caption:
                self._unread_tray.append(self._caption)
            self._caption = ""
            self._shown_at_ms = None
            self._visibility = PillVisibility.HIDDEN_TRAY
        return self._visibility

    def show_approval_card(
        self,
        request: ApprovalRequest,
        *,
        source: str,
        effect_summary: str,
        payload_preview: str,
        recipient: str,
        scope_summary: str,
        now_ms: int,
        monitor: MonitorGeometry,
    ) -> ApprovalCardModel:
        """Display a stationary bottom-right approval card, invalidating any prior press."""
        if not isinstance(request, ApprovalRequest):
            raise TypeError("request must be an ApprovalRequest")
        if request.request_id in self._consumed_requests:
            raise ValueError(f"approval request already consumed: {request.request_id!r}")
        if now_ms >= request.expires_ms:
            raise ValueError("cannot display an already expired approval request")

        # Always clear any mouse press held from before this card appeared (AC-05).
        self._clear_press()
        anchor = _compute_bottom_right_anchor(
            monitor,
            width_qt=APPROVAL_CARD_WIDTH_QT,
            height_qt=APPROVAL_CARD_HEIGHT_QT,
        )
        card = ApprovalCardModel(
            request_id=request.request_id,
            action_digest=request.action_digest,
            validity_key=request.validity_key,
            source=sanitize_untrusted_text(source).display,
            effect_summary=sanitize_untrusted_text(effect_summary).display,
            payload_preview=sanitize_untrusted_text(payload_preview).display,
            recipient=sanitize_untrusted_text(recipient).display,
            scope_summary=sanitize_untrusted_text(scope_summary).display,
            expires_at_ms=request.expires_ms,
            displayed_at_ms=max(now_ms, request.presented_at_ms),
            min_evidence_seq=request.min_evidence_seq,
            anchor_rect_qt=anchor,
        )
        self._active_card = card
        self._visibility = PillVisibility.APPROVAL_CARD
        return card

    def on_mouse_down(
        self,
        *,
        now_ms: int,
        inside_approve_btn: bool,
        inside_deny_btn: bool,
        is_guide_click: bool = False,
    ) -> None:
        """Record press onset only on an active stationary approval card (never Guide clicks)."""
        if is_guide_click or self._active_card is None:
            self._clear_press()
            return
        if now_ms < self._active_card.displayed_at_ms or now_ms >= self._active_card.expires_at_ms:
            self._clear_press()
            return
        if inside_approve_btn and not inside_deny_btn:
            self._press_started_at_ms = now_ms
            self._press_target = "approve"
            self._press_request_id = self._active_card.request_id
        elif inside_deny_btn and not inside_approve_btn:
            self._press_started_at_ms = now_ms
            self._press_target = "deny"
            self._press_request_id = self._active_card.request_id
        else:
            self._clear_press()

    def on_mouse_up(
        self,
        *,
        now_ms: int,
        inside_approve_btn: bool,
        inside_deny_btn: bool,
        is_guide_click: bool = False,
    ) -> ApprovalDecisionEvent | None:
        """Complete a bound mouse decision if press+release both matched the active card."""
        card = self._active_card
        if is_guide_click or card is None:
            self._clear_press()
            return None
        if now_ms >= card.expires_at_ms:
            self._collapse_card()
            return None

        target = self._press_target
        started = self._press_started_at_ms
        req_id = self._press_request_id
        self._clear_press()

        if (
            target is None
            or started is None
            or req_id != card.request_id
            or started < card.displayed_at_ms
            or now_ms < started
        ):
            return None

        approved: bool | None = None
        if target == "approve" and inside_approve_btn and not inside_deny_btn:
            approved = True
        elif target == "deny" and inside_deny_btn and not inside_approve_btn:
            approved = False
        if approved is None:
            return None

        self._mouse_seq = max(self._mouse_seq + 1, card.min_evidence_seq + 1)
        self._consumed_requests.add(card.request_id)
        self._collapse_card()
        return ApprovalDecisionEvent(
            request_id=card.request_id,
            action_digest=card.action_digest,
            validity_key=card.validity_key,
            approved=approved,
            channel="mouse",
            decided_at_ms=now_ms,
            evidence_seq=self._mouse_seq,
        )

    def on_keyboard_decision(
        self,
        *,
        now_ms: int,
        approved: bool,
        chord_seq: int,
    ) -> ApprovalDecisionEvent | None:
        """Bind a physical Ctrl+Alt+Y / Escape decision to the active non-expired card."""
        card = self._active_card
        if card is None:
            return None
        if now_ms < card.displayed_at_ms or now_ms >= card.expires_at_ms:
            self._collapse_card()
            return None
        min_required = max(card.min_evidence_seq, self._last_keyboard_seq)
        if type(chord_seq) is not int or chord_seq <= min_required:
            return None
        self._last_keyboard_seq = chord_seq
        self._consumed_requests.add(card.request_id)
        self._collapse_card()
        return ApprovalDecisionEvent(
            request_id=card.request_id,
            action_digest=card.action_digest,
            validity_key=card.validity_key,
            approved=approved,
            channel="keyboard",
            decided_at_ms=now_ms,
            evidence_seq=chord_seq,
        )

    def on_focus_lost(self) -> None:
        """Invalidate and collapse any active approval card on focus change (AC-05, T5)."""
        self._collapse_card()

    def on_stop_clicked(self) -> None:
        """Record STOP activation and immediately collapse any approval card or micro-sliver."""
        self._stop_requested_count += 1
        self._collapse_card()
        self._caption = ""
        self._shown_at_ms = None

    def verify_capture_exclusion(self, hwnd: int) -> bool:
        ok = self._verifier.verify_hwnd_excluded(hwnd)
        self._affinity_verified = ok
        return ok


def create_control_pill_window(controller: ControlPillController) -> object:
    """Instantiate a non-activating bottom-right PySide6 ControlPillWindow (lazy PySide6)."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

    class _ControlPillWindow(QWidget):
        def __init__(self) -> None:
            super().__init__(
                None,
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
                | Qt.WindowType.WindowDoesNotAcceptFocus,
            )
            self._controller = controller
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setAccessibleName("KAYA Control Pill")
            root = QVBoxLayout(self)
            top = QHBoxLayout()
            self._label = QLabel("", self)
            self._stop_btn = QPushButton("STOP", self)
            self._stop_btn.setAccessibleName("Emergency Stop KAYA")
            self._stop_btn.clicked.connect(self._controller.on_stop_clicked)
            top.addWidget(self._label)
            top.addWidget(self._stop_btn)
            root.addLayout(top)
            self._detail = QLabel("", self)
            self._detail.setVisible(False)
            root.addWidget(self._detail)
            self.resize(int(MICRO_SLIVER_WIDTH_QT), int(MICRO_SLIVER_HEIGHT_QT))
            self._apply_win32_flags()

        def _apply_win32_flags(self) -> bool:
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
            cur = int(user32.GetWindowLongPtrW(hwnd, gwl_exstyle))
            user32.SetWindowLongPtrW(hwnd, gwl_exstyle, cur | 0x08000000 | 0x00000080)
            return self._controller.verify_capture_exclusion(hwnd)

        def sync_render(self) -> None:
            vis = self._controller.visibility
            if vis is PillVisibility.HIDDEN_TRAY:
                self.hide()
                return
            card = self._controller.active_card
            if vis is PillVisibility.APPROVAL_CARD and card is not None:
                ax, ay, aw, ah = card.anchor_rect_qt
                self._label.setText(f"{card.effect_summary} -> {card.recipient}")
                self._detail.setText(f"{card.source} | {card.payload_preview} | {card.scope_summary}")
                self._detail.setVisible(True)
                self.setGeometry(round(ax), round(ay), round(aw), round(ah))
            else:
                self._label.setText(self._controller.caption)
                self._detail.setVisible(False)
                self.resize(int(MICRO_SLIVER_WIDTH_QT), int(MICRO_SLIVER_HEIGHT_QT))
            self.show()
            if not self._apply_win32_flags():
                self.hide()

    return _ControlPillWindow()


def create_tray_controller(
    controller: ControlPillController, *, on_quit: object | None = None
) -> object:
    """Create a Windows System Tray icon with 1-click STOP and Quit actions (lazy PySide6)."""
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QApplication, QMenu, QStyle, QSystemTrayIcon

    class _KayaSystemTrayIcon(QSystemTrayIcon):
        def __init__(self) -> None:
            super().__init__()
            app = QApplication.instance()
            style = getattr(app, "style", None)
            if callable(style):
                st = style()
                if st is not None:
                    self.setIcon(st.standardIcon(QStyle.StandardPixmap.SP_ComputerIcon))
            self.setToolTip("KAYA (Read-Only Guide — Idle)")
            self._menu = QMenu()
            stop_action = QAction("Emergency STOP", self._menu)
            stop_action.triggered.connect(controller.on_stop_clicked)
            self._menu.addAction(stop_action)
            if callable(on_quit):
                quit_action = QAction("Quit KAYA", self._menu)
                quit_action.triggered.connect(on_quit)
                self._menu.addAction(quit_action)
            self.setContextMenu(self._menu)

    return _KayaSystemTrayIcon()
