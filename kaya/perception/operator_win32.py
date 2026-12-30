"""Read-only Win32GuideOperator implementing DeviceOperator (AC-04, AC-06, AC-09).

Exposes ZERO actuation methods: only observe(), capture_deictic_anchor(), render_hud(),
plus read-only target verification, frame lease release, byte-flow counters, and close().
Enforces AuthLedger.check_scope(..., effect_level=EffectLevel.PURE_READ) before any UIA,
WGC, or OCR read, follows least-necessary observation routing (UIA-only first), subtracts
UIA elapsed time from OCR deadlines, verifies HUD display-affinity exclusion before
visual capture, and keeps written_bytes strictly 0.
"""

from __future__ import annotations

import pathlib
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from kaya.core.coords import phys_to_vlm_norm
from kaya.core.schemas import (
    DeicticAnchor,
    EffectLevel,
    EpochPair,
    HudViewModel,
    ObservationBundle,
    RectPhys,
)
from kaya.perception.win32_ocr import DEFAULT_OCR_DEADLINE_MS, OcrPipeline
from kaya.perception.win32_uia import DEFAULT_CALLER_DEADLINE_MS, UiaScopeTarget, UiaWorker
from kaya.perception.win32_vision import VisionSessionManager
from kaya.safety.ledger import AuthLedger
from kaya.safety.sanitizer import sanitize_untrusted_text

DEFAULT_MAX_SKEW_QPC: int = 50_000_000  # ~5 s at 10 MHz QPC
DEFAULT_FIRST_FRAME_WAIT_MS: int = 120
_BROWSER_EXES: frozenset[str] = frozenset(
    {
        "chrome.exe",
        "msedge.exe",
        "brave.exe",
        "firefox.exe",
        "vivaldi.exe",
        "opera.exe",
        "arc.exe",
    }
)
_QUNS_BLOCKED: frozenset[int] = frozenset({1, 2, 3, 4})
_QUNS_SAFE: int = 5


def classify_user_notification_state(state: int | None) -> bool | None:
    """Map Win32 QUERY_USER_NOTIFICATION_STATE to is_secure_or_fullscreen_game."""
    if type(state) is not int:
        return None
    if state == _QUNS_SAFE:
        return False
    if state in _QUNS_BLOCKED:
        return True
    return None


def classify_browser_exe(exe_name: str) -> bool:
    """Return True if executable basename is a recognized desktop web browser."""
    if type(exe_name) is not str:
        return False
    return exe_name.strip().casefold() in _BROWSER_EXES


def build_window_source_id(*, exe: str, pid: int, hwnd: int) -> str:
    """Build a canonical source_id tying exe basename, process ID, and window handle."""
    clean_exe = exe.strip().casefold() or "unknown"
    return f"app:{clean_exe}:{pid}:{hwnd}"
_ANCHOR_AUTH_RE = re.compile(
    r"\b(?:password|passcode|passkey|one[\s-]?time[\s-]?(?:code|password|pin)|"
    r"2fa|mfa|otp|two[\s-]?factor|verification[\s-]?code|security[\s-]?code|"
    r"cvv|cvc|pin[\s-]?code|seed[\s-]?phrase|recovery[\s-]?key)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ByteFlowCounters:
    """Separate acquisition/inspection/transfer/retention/write byte accounting (Layer 2)."""

    acquired_bytes: int
    inspected_bytes: int
    sent_bytes: int
    retained_bytes: int
    written_bytes: int = 0


@dataclass(frozen=True, slots=True)
class ForegroundWindowSnapshot:
    """Read-only metadata snapshot of the current foreground window."""

    hwnd: int
    pid: int
    exe: str
    title: str
    source_id: str
    dwm_bounds_phys: RectPhys
    is_elevated: bool | None
    is_secure_or_fullscreen_game: bool | None
    is_browser: bool
    cursor_phys: tuple[int, int]
    selected_text: str | None = None


class WindowInfoProvider(Protocol):
    """Supplies foreground window metadata, verified HUD exclusion, and monotonic clocks."""

    def get_foreground(self) -> ForegroundWindowSnapshot | None: ...

    def is_hud_excluded_verified(self) -> bool: ...

    def now_qpc(self) -> int: ...

    def now_ms(self) -> int: ...


class Win32GuideOperator:
    """Read-only Windows DeviceOperator for Slice 2 Guide mode (0 actuation methods)."""

    def __init__(
        self,
        *,
        session_id: str,
        task_id: str,
        ledger: AuthLedger,
        window_info: WindowInfoProvider,
        uia_worker: UiaWorker,
        vision_manager: VisionSessionManager | None = None,
        ocr_pipeline: OcrPipeline | None = None,
        hud_sink: Callable[[HudViewModel], None] | None = None,
        epoch_provider: Callable[[], EpochPair] | None = None,
        turn_gen_provider: Callable[[], int] | None = None,
        uia_deadline_ms: int = DEFAULT_CALLER_DEADLINE_MS,
        ocr_deadline_ms: int = DEFAULT_OCR_DEADLINE_MS,
        max_skew_qpc: int = DEFAULT_MAX_SKEW_QPC,
    ) -> None:
        if type(session_id) is not str or not session_id.strip():
            raise ValueError("session_id must be a non-empty str")
        if type(task_id) is not str or not task_id.strip():
            raise ValueError("task_id must be a non-empty str")
        if not isinstance(ledger, AuthLedger):
            raise TypeError("ledger must be an AuthLedger")
        if not isinstance(uia_worker, UiaWorker):
            raise TypeError("uia_worker must be a UiaWorker")
        if vision_manager is not None and not isinstance(vision_manager, VisionSessionManager):
            raise TypeError("vision_manager must be a VisionSessionManager or None")
        if ocr_pipeline is not None and not isinstance(ocr_pipeline, OcrPipeline):
            raise TypeError("ocr_pipeline must be an OcrPipeline or None")

        self._session_id = session_id
        self._task_id = task_id
        self._ledger = ledger
        self._window_info = window_info
        self._uia_worker = uia_worker
        self._vision_manager = vision_manager
        self._ocr_pipeline = ocr_pipeline
        self._hud_sink = hud_sink
        self._epoch_provider = epoch_provider
        self._turn_gen_provider = turn_gen_provider
        self._uia_deadline_ms = uia_deadline_ms
        self._ocr_deadline_ms = ocr_deadline_ms
        self._max_skew_qpc = max_skew_qpc
        self._obs_seq: int = 0
        self._acquired_bytes: int = 0
        self._inspected_bytes: int = 0
        self._sent_bytes: int = 0
        self._rendered_views: list[HudViewModel] = []

    @property
    def byte_counters(self) -> ByteFlowCounters:
        retained = (
            self._vision_manager.pool.stats.retained_bytes
            if self._vision_manager is not None
            else 0
        )
        return ByteFlowCounters(
            acquired_bytes=self._acquired_bytes,
            inspected_bytes=self._inspected_bytes,
            sent_bytes=self._sent_bytes,
            retained_bytes=retained,
            written_bytes=0,
        )

    @property
    def rendered_hud_views(self) -> tuple[HudViewModel, ...]:
        return tuple(self._rendered_views)

    def _current_epoch_and_gen(self) -> tuple[EpochPair, int]:
        epoch = (0, 0) if self._epoch_provider is None else self._epoch_provider()
        turn_gen = 0 if self._turn_gen_provider is None else self._turn_gen_provider()
        return (epoch, turn_gen)

    def _require_read_scope(
        self,
        *,
        grant_id: str,
        fg: ForegroundWindowSnapshot,
        data_class: str | None = None,
    ) -> None:
        now_ms = self._window_info.now_ms()
        check = self._ledger.check_scope(
            grant_id,
            now_ms=now_ms,
            source=fg.source_id,
            effect_level=EffectLevel.PURE_READ,
            data_class=data_class,
        )
        if not check.allowed:
            raise PermissionError(f"read scope denied for {fg.source_id!r}: {check.reason}")

    def _build_fail_closed_bundle(
        self,
        *,
        obs_id: str,
        fg: ForegroundWindowSnapshot,
        protection: str,
        captured_qpc: int,
        uia_timed_out: bool = False,
        fg_verified_origin: str | None = None,
        fg_display_address: str | None = None,
        focused_is_password: bool | None = None,
        has_auth_or_password_screen: bool | None = None,
    ) -> ObservationBundle:
        epoch_pair, turn_gen = self._current_epoch_and_gen()
        return ObservationBundle(
            obs_id=obs_id,
            session_id=self._session_id,
            task_id=self._task_id,
            source_id=fg.source_id,
            protection=protection,
            epoch_pair=epoch_pair,
            turn_gen=turn_gen,
            captured_qpc=captured_qpc,
            capture_rect_phys=fg.dwm_bounds_phys,
            fg_hwnd=fg.hwnd,
            fg_pid=fg.pid,
            fg_exe=fg.exe,
            fg_title="",
            fg_verified_origin=fg_verified_origin,
            fg_display_address=fg_display_address,
            is_elevated=fg.is_elevated,
            focused_is_password=focused_is_password,
            has_auth_or_password_screen=has_auth_or_password_screen,
            is_secure_or_fullscreen_game=fg.is_secure_or_fullscreen_game,
            uia_timed_out=uia_timed_out,
            nodes=(),
            frame_lease_id=None,
            thumb_160x90_hash=None,
        )

    async def observe(
        self, *, grant_id: str, need_image: bool = False, force_ocr: bool = False
    ) -> ObservationBundle:
        """Perform a scoped, least-necessary read-only observation of the foreground window."""
        if type(need_image) is not bool:
            raise TypeError("need_image must be a bool")
        if type(force_ocr) is not bool:
            raise TypeError("force_ocr must be a bool")

        fg = self._window_info.get_foreground()
        if fg is None:
            raise RuntimeError("no foreground window available for observation")

        # 1. Scope-before-read (AC-06): fail closed BEFORE touching UIA, WGC, or OCR.
        self._require_read_scope(grant_id=grant_id, fg=fg)
        if need_image or force_ocr:
            self._require_read_scope(grant_id=grant_id, fg=fg, data_class="screen_pixels")

        self._obs_seq += 1
        obs_id = f"obs-{self._obs_seq}"
        captured_qpc = max(0, int(self._window_info.now_qpc()))

        # 2. UIA pass first (least-necessary observation path).
        target = UiaScopeTarget(
            hwnd=fg.hwnd,
            pid=fg.pid,
            exe=fg.exe,
            title=fg.title,
            source_id=fg.source_id,
            is_elevated=fg.is_elevated,
            is_secure_or_fullscreen_game=fg.is_secure_or_fullscreen_game,
            is_browser=fg.is_browser,
        )
        uia_res = self._uia_worker.collect_observation(
            obs_id=obs_id,
            target=target,
            scope_permitted=True,
            deadline_ms=self._uia_deadline_ms,
        )
        self._acquired_bytes += uia_res.acquired_bytes
        self._inspected_bytes += uia_res.acquired_bytes

        if not uia_res.ok or uia_res.protection != "PERMITTED":
            return self._build_fail_closed_bundle(
                obs_id=obs_id,
                fg=fg,
                protection=uia_res.protection,
                captured_qpc=captured_qpc,
                uia_timed_out=uia_res.uia_timed_out,
                fg_verified_origin=uia_res.fg_verified_origin,
                fg_display_address=uia_res.fg_display_address,
                focused_is_password=uia_res.focused_is_password,
                has_auth_or_password_screen=uia_res.has_auth_or_password_screen,
            )

        nodes = list(uia_res.nodes)
        frame_lease_id: str | None = None
        thumb_hash: int | None = None
        capture_rect = fg.dwm_bounds_phys

        # 3. Conditional WGC capture (+ optional OCR) only when requested and HUD excluded.
        if need_image or force_ocr:
            if self._vision_manager is None or not self._window_info.is_hud_excluded_verified():
                if self._vision_manager is not None:
                    self._vision_manager.pool.revoke_all()
                return self._build_fail_closed_bundle(
                    obs_id=obs_id,
                    fg=fg,
                    protection="UNKNOWN",
                    captured_qpc=captured_qpc,
                    fg_verified_origin=uia_res.fg_verified_origin,
                    fg_display_address=uia_res.fg_display_address,
                    focused_is_password=uia_res.focused_is_password,
                    has_auth_or_password_screen=None,
                )

            started_transient_session = False
            if not self._vision_manager.matches_active_session(
                hwnd=fg.hwnd,
                source_id=fg.source_id,
                dwm_bounds_phys=fg.dwm_bounds_phys,
            ):
                try:
                    self._vision_manager.start_session(
                        hwnd=fg.hwnd,
                        source_id=fg.source_id,
                        dwm_bounds_phys=fg.dwm_bounds_phys,
                        scope_permitted=True,
                        hud_excluded_verified=True,
                    )
                    started_transient_session = True
                except (PermissionError, RuntimeError):
                    return self._build_fail_closed_bundle(
                        obs_id=obs_id,
                        fg=fg,
                        protection="UNKNOWN",
                        captured_qpc=captured_qpc,
                        fg_verified_origin=uia_res.fg_verified_origin,
                        fg_display_address=uia_res.fg_display_address,
                        focused_is_password=uia_res.focused_is_password,
                        has_auth_or_password_screen=None,
                    )

            wait_ms = DEFAULT_FIRST_FRAME_WAIT_MS if started_transient_session else 0
            lease = self._vision_manager.acquire_frame(
                source_id=fg.source_id,
                wait_timeout_ms=wait_ms,
            )
            if lease is None or abs(captured_qpc - lease.captured_qpc) > self._max_skew_qpc:
                if lease is not None:
                    self._vision_manager.pool.release_lease(lease.lease_id)
                return self._build_fail_closed_bundle(
                    obs_id=obs_id,
                    fg=fg,
                    protection="UNKNOWN",
                    captured_qpc=captured_qpc,
                    fg_verified_origin=uia_res.fg_verified_origin,
                    fg_display_address=uia_res.fg_display_address,
                    focused_is_password=uia_res.focused_is_password,
                    has_auth_or_password_screen=None,
                )

            frame_bytes = self._vision_manager.pool.read_leased_bytes(lease.lease_id)
            self._acquired_bytes += len(frame_bytes)
            self._inspected_bytes += len(frame_bytes)
            capture_rect = lease.content_rect_phys
            thumb_hash = lease.thumb_160x90_hash

            if force_ocr:
                remaining_ms = self._ocr_deadline_ms - uia_res.elapsed_ms
                if self._ocr_pipeline is None:
                    self._vision_manager.pool.release_lease(lease.lease_id)
                    return self._build_fail_closed_bundle(
                        obs_id=obs_id,
                        fg=fg,
                        protection="UNKNOWN",
                        captured_qpc=captured_qpc,
                        fg_verified_origin=uia_res.fg_verified_origin,
                        fg_display_address=uia_res.fg_display_address,
                        focused_is_password=uia_res.focused_is_password,
                        has_auth_or_password_screen=None,
                    )
                ocr_res = self._ocr_pipeline.run_ocr(
                    bgra_bytes=frame_bytes,
                    width=lease.width,
                    height=lease.height,
                    origin_phys=(lease.content_rect_phys.left, lease.content_rect_phys.top),
                    uia_nodes=uia_res.nodes,
                    remaining_budget_ms=remaining_ms,
                    scope_permitted=True,
                )
                if not ocr_res.ok:
                    self._vision_manager.pool.release_lease(lease.lease_id)
                    prot = "RESTRICTED" if ocr_res.has_auth_or_password_screen else "UNKNOWN"
                    return self._build_fail_closed_bundle(
                        obs_id=obs_id,
                        fg=fg,
                        protection=prot,
                        captured_qpc=captured_qpc,
                        fg_verified_origin=uia_res.fg_verified_origin,
                        fg_display_address=uia_res.fg_display_address,
                        focused_is_password=uia_res.focused_is_password,
                        has_auth_or_password_screen=ocr_res.has_auth_or_password_screen,
                    )
                nodes.extend(ocr_res.nodes)

            if need_image:
                frame_lease_id = lease.lease_id
            else:
                self._vision_manager.pool.release_lease(lease.lease_id)
                if started_transient_session:
                    self._vision_manager.stop_session()

        epoch_pair, turn_gen = self._current_epoch_and_gen()
        safe_title = sanitize_untrusted_text(fg.title).display
        self._sent_bytes += len(safe_title.encode("utf-8"))
        return ObservationBundle(
            obs_id=obs_id,
            session_id=self._session_id,
            task_id=self._task_id,
            source_id=fg.source_id,
            protection="PERMITTED",
            epoch_pair=epoch_pair,
            turn_gen=turn_gen,
            captured_qpc=captured_qpc,
            capture_rect_phys=capture_rect,
            fg_hwnd=fg.hwnd,
            fg_pid=fg.pid,
            fg_exe=fg.exe,
            fg_title=safe_title,
            fg_verified_origin=uia_res.fg_verified_origin,
            fg_display_address=uia_res.fg_display_address,
            is_elevated=fg.is_elevated,
            focused_is_password=False,
            has_auth_or_password_screen=False,
            is_secure_or_fullscreen_game=fg.is_secure_or_fullscreen_game,
            uia_timed_out=False,
            nodes=tuple(nodes),
            frame_lease_id=frame_lease_id,
            thumb_160x90_hash=thumb_hash,
        )

    async def capture_deictic_anchor(self, *, grant_id: str) -> DeicticAnchor:
        """Capture a scoped cursor/selection anchor with strict Layer 2 / T6 screening."""
        fg = self._window_info.get_foreground()
        if fg is None:
            raise RuntimeError("no foreground window available for deictic anchor")
        self._require_read_scope(grant_id=grant_id, fg=fg)

        if fg.is_elevated is not False or fg.is_secure_or_fullscreen_game is not False:
            raise PermissionError(
                "deictic anchor blocked on elevated, secure, fullscreen-game, or unknown surface"
            )
        if _ANCHOR_AUTH_RE.search(sanitize_untrusted_text(fg.title).comparison) is not None:
            raise PermissionError("deictic anchor blocked on auth/password window title")

        cx, cy = fg.cursor_phys
        bounds = fg.dwm_bounds_phys
        cursor_norm: tuple[int, int] | None = None
        if bounds.left <= cx < bounds.right and bounds.top <= cy < bounds.bottom:
            cursor_norm = phys_to_vlm_norm(cx, cy, bounds)

        selected: str | None = None
        if fg.selected_text is not None:
            san = sanitize_untrusted_text(fg.selected_text)
            if _ANCHOR_AUTH_RE.search(san.comparison) is None:
                cleaned = san.display.strip()
                selected = cleaned or None

        return DeicticAnchor(
            cursor_phys=fg.cursor_phys,
            cursor_norm_in_window=cursor_norm,
            hovered_node_ref=None,
            hovered_node_name=None,
            selected_text=selected,
            fg_hwnd=fg.hwnd,
            fg_exe=fg.exe,
            fg_title=sanitize_untrusted_text(fg.title).display,
            fg_verified_origin=None,
            fg_display_address=None,
        )

    def render_hud(self, view_model: HudViewModel) -> None:
        if not isinstance(view_model, HudViewModel):
            raise TypeError("view_model must be a HudViewModel")
        self._rendered_views.append(view_model)
        if self._hud_sink is not None:
            self._hud_sink(view_model)

    def verify_guide_target(self, *, obs_id: str, ref: str, source_id: str) -> bool:
        """Read-only target check confirming (obs_id, ref) is still valid for source_id."""
        fg = self._window_info.get_foreground()
        if fg is None or fg.source_id != source_id:
            return False
        return self._uia_worker.verify_cached_target(obs_id=obs_id, ref=ref, source_id=source_id)

    def release_frame_lease(self, lease_id: str) -> None:
        if self._vision_manager is not None:
            self._vision_manager.pool.release_lease(lease_id)

    def close(self) -> None:
        self._uia_worker.close()
        if self._vision_manager is not None:
            self._vision_manager.stop_session()


class Win32WindowInfoProvider:
    """Concrete Windows implementation of WindowInfoProvider (lazy ctypes calls)."""

    def __init__(
        self,
        *,
        hud_excluded_checker: Callable[[], bool] | None = None,
        source_id_builder: Callable[[str, int, int], str] | None = None,
        target_hwnd_override: int | None = None,
    ) -> None:
        self._hud_excluded_checker = hud_excluded_checker
        self._source_id_builder = source_id_builder
        self._target_hwnd_override = target_hwnd_override
        self._t0 = time.monotonic()

    def is_hud_excluded_verified(self) -> bool:
        if self._hud_excluded_checker is None:
            return False
        return bool(self._hud_excluded_checker())

    def now_ms(self) -> int:
        return max(0, int((time.monotonic() - self._t0) * 1000))

    def now_qpc(self) -> int:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.QueryPerformanceCounter.argtypes = [ctypes.POINTER(ctypes.c_int64)]
            k32.QueryPerformanceCounter.restype = wintypes.BOOL
            qpc = ctypes.c_int64(0)
            if k32.QueryPerformanceCounter(ctypes.byref(qpc)):
                return max(0, int(qpc.value))
        return time.monotonic_ns()

    def get_foreground(self) -> ForegroundWindowSnapshot | None:
        if sys.platform != "win32":
            return None
        import ctypes
        from ctypes import wintypes

        from kaya.platform_win32 import query_window_dwm_bounds

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
        shell32.SHQueryUserNotificationState.restype = ctypes.c_long

        hwnd = (
            self._target_hwnd_override
            if self._target_hwnd_override is not None
            else int(user32.GetForegroundWindow() or 0)
        )
        if hwnd <= 0:
            return None

        dwm_bounds = query_window_dwm_bounds(hwnd)
        if dwm_bounds is None:
            return None

        pid_dw = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_dw))
        pid = int(pid_dw.value)
        if pid <= 0:
            return None

        title_len = int(user32.GetWindowTextLengthW(hwnd))
        title = ""
        if title_len > 0:
            buf = ctypes.create_unicode_buffer(title_len + 1)
            user32.GetWindowTextW(hwnd, buf, title_len + 1)
            title = buf.value

        exe = ""
        is_elevated: bool | None = None
        proc_handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if proc_handle:
            try:
                name_len = wintypes.DWORD(512)
                name_buf = ctypes.create_unicode_buffer(512)
                if kernel32.QueryFullProcessImageNameW(
                    proc_handle, 0, name_buf, ctypes.byref(name_len)
                ):
                    exe = pathlib.Path(name_buf.value).name
                tok = wintypes.HANDLE()
                if advapi32.OpenProcessToken(proc_handle, 0x0008, ctypes.byref(tok)):  # TOKEN_QUERY
                    try:
                        elev = wintypes.DWORD(0)
                        ret_len = wintypes.DWORD(0)
                        if advapi32.GetTokenInformation(
                            tok, 20, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
                        ):
                            is_elevated = bool(elev.value)
                    finally:
                        kernel32.CloseHandle(tok)
            finally:
                kernel32.CloseHandle(proc_handle)

        quns = ctypes.c_int(0)
        hr = int(shell32.SHQueryUserNotificationState(ctypes.byref(quns)))
        is_game = classify_user_notification_state(int(quns.value) if hr == 0 else None)

        pt = wintypes.POINT()
        cursor_xy = (int(pt.x), int(pt.y)) if user32.GetCursorPos(ctypes.byref(pt)) else (0, 0)

        source_id = (
            self._source_id_builder(exe, pid, hwnd)
            if self._source_id_builder is not None
            else build_window_source_id(exe=exe, pid=pid, hwnd=hwnd)
        )
        return ForegroundWindowSnapshot(
            hwnd=hwnd,
            pid=pid,
            exe=exe,
            title=title,
            source_id=source_id,
            dwm_bounds_phys=dwm_bounds,
            is_elevated=is_elevated,
            is_secure_or_fullscreen_game=is_game,
            is_browser=classify_browser_exe(exe),
            cursor_phys=cursor_xy,
            selected_text=None,
        )
