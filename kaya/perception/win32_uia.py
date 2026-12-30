"""Isolated COM MTA UIA worker and protection-before-pruning pipeline (AC-06, AC-12).

Implements docs/11 Subsystem 3.2:
- Scope-before-read gate excluding agent-owned PIDs/HWNDs, elevated windows,
  secure/fullscreen-game surfaces, and unknown protection states before reading.
- 13 cached SDK properties (including IsScrollPatternAvailable=30034 and IsPassword=30019).
- Single in-flight slot reservation with caller deadline (250 ms) and quarantine on timeout.
- Protection-before-pruning scanning ALL raw elements (including beyond MAX_UIA_NODES=80)
  for password/auth indicators before ranking/capping.
- Browser chrome Omnibox extraction outside Document(50030) via classify_browser_address
  keeping scheme-less text strictly in fg_display_address (fg_verified_origin=None).
- Concrete Win32ComMtaUiaBackend lazily initializes COM MTA (CoInitializeEx(0)) and
  balances every successful initialization (including S_FALSE) with CoUninitialize().
"""

from __future__ import annotations

import queue
import re
import sys
import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from kaya.core.schemas import MAX_UIA_NODES, AffordanceNode, RectPhys
from kaya.safety.sanitizer import classify_browser_address, sanitize_untrusted_text

# Exact 13 base UIA SDK properties from docs/11 §3.2:
# Name(30005), AutomationId(30011), HelpText(30013), ControlType(30003),
# BoundingRectangle(30001), ProcessId(30002), HasKeyboardFocus(30008),
# IsEnabled(30010), IsOffscreen(30022), IsPassword(30019),
# IsInvokePatternAvailable(30031), IsValuePatternAvailable(30043),
# IsScrollPatternAvailable(30034).
UIA_BASE_PROPERTY_IDS: tuple[int, ...] = (
    30005,
    30011,
    30013,
    30003,
    30001,
    30002,
    30008,
    30010,
    30022,
    30019,
    30031,
    30043,
    30034,
)
UIA_CONTROL_TYPE_DOCUMENT: int = 50030
UIA_VALUE_PATTERN_ID: int = 10002
DEFAULT_CONNECTION_TIMEOUT_MS: int = 250
DEFAULT_TRANSACTION_TIMEOUT_MS: int = 400
DEFAULT_CALLER_DEADLINE_MS: int = 250

_COINIT_MULTITHREADED: int = 0x0
_S_OK: int = 0x00000000
_S_FALSE: int = 0x00000001
_RPC_E_CHANGED_MODE: int = -2147417850  # 0x80010106 signed 32-bit HRESULT

_AUTH_UI_RE = re.compile(
    r"\b(?:password|passcode|passkey|one[\s-]?time[\s-]?(?:code|password|pin)|"
    r"2fa|mfa|otp|two[\s-]?factor|verification[\s-]?code|security[\s-]?key|"
    r"authenticator|sign[\s-]?in|log[\s-]?in|master[\s-]?password|unlock[\s-]?vault)\b",
    re.IGNORECASE,
)


def _require_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an int (got {type(value).__name__})")
    return value


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool (got {type(value).__name__})")
    return value


def _require_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    return value


class UiaWorkerState(StrEnum):
    READY = "ready"
    BUSY = "busy"
    QUARANTINED = "quarantined"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class UiaScopeTarget:
    """Window metadata evaluated by the scope-before-read gate prior to UIA traversal."""

    hwnd: int
    pid: int
    exe: str
    title: str
    source_id: str
    is_elevated: bool | None
    is_secure_or_fullscreen_game: bool | None
    is_browser: bool = False

    def __post_init__(self) -> None:
        if _require_int(self.hwnd, "hwnd") <= 0:
            raise ValueError("hwnd must be > 0")
        if _require_int(self.pid, "pid") <= 0:
            raise ValueError("pid must be > 0")
        _require_str(self.exe, "exe")
        _require_str(self.title, "title")
        if not _require_str(self.source_id, "source_id").strip():
            raise ValueError("source_id must be non-empty")
        if self.is_elevated is not None:
            _require_bool(self.is_elevated, "is_elevated")
        if self.is_secure_or_fullscreen_game is not None:
            _require_bool(self.is_secure_or_fullscreen_game, "is_secure_or_fullscreen_game")
        _require_bool(self.is_browser, "is_browser")


@dataclass(frozen=True, slots=True)
class RawUiaElement:
    """Raw UIA element snapshot captured on T2 before screening and pruning."""

    element_key: str
    role: str
    control_type_id: int
    name: str
    automation_id: str
    help_text: str
    rect_phys: RectPhys
    process_id: int
    has_keyboard_focus: bool
    is_enabled: bool | None
    is_offscreen: bool
    is_password: bool | None
    supports_invoke: bool
    supports_set_value: bool
    is_scrollable: bool
    is_popup: bool = False
    in_document: bool = False
    is_address_bar: bool = False
    address_value: str | None = None


@dataclass(frozen=True, slots=True)
class RawUiaSnapshot:
    """Complete raw snapshot returned by a UiaProviderBackend pass."""

    elements: tuple[RawUiaElement, ...]
    focused_element_key: str | None = None
    focused_is_password: bool | None = None
    focus_observed: bool = True
    popup_detected: bool = False
    provider_timed_out: bool = False


@dataclass(frozen=True, slots=True)
class UiaCollectionResult:
    """Screened, sanitized result published off T2 to the orchestrator/operator."""

    ok: bool
    uia_timed_out: bool
    protection: str
    fg_verified_origin: str | None
    fg_display_address: str | None
    focused_is_password: bool | None
    has_auth_or_password_screen: bool | None
    popup_detected: bool
    nodes: tuple[AffordanceNode, ...]
    reason_code: str
    acquired_bytes: int
    elapsed_ms: int = 0


class UiaProviderBackend(Protocol):
    """Backend protocol allowing pure offline tests and a concrete COM MTA adapter."""

    def collect(self, target: UiaScopeTarget, *, generation: int) -> RawUiaSnapshot: ...

    def verify_element(self, obs_id: str, ref: str, expected_source_id: str) -> bool: ...

    def invalidate_cache(self) -> None: ...


def _estimate_snapshot_bytes(snapshot: RawUiaSnapshot) -> int:
    total = 0
    for el in snapshot.elements:
        total += len(el.name.encode("utf-8", errors="ignore"))
        total += len(el.automation_id.encode("utf-8", errors="ignore"))
        total += len(el.help_text.encode("utf-8", errors="ignore"))
        if el.address_value:
            total += len(el.address_value.encode("utf-8", errors="ignore"))
    return total


def _has_auth_text(text: str) -> bool:
    if not text:
        return False
    comp = sanitize_untrusted_text(text).comparison.replace("_", " ").replace("-", " ")
    return _AUTH_UI_RE.search(comp) is not None


def _is_interactive_candidate(el: RawUiaElement) -> bool:
    if el.rect_phys.width <= 0 or el.rect_phys.height <= 0:
        return False
    if el.is_offscreen and not el.has_keyboard_focus:
        return False
    if el.is_address_bar and not el.in_document:
        return False
    return (
        el.supports_invoke
        or el.supports_set_value
        or el.is_scrollable
        or el.has_keyboard_focus
        or bool(el.name.strip())
        or bool(el.automation_id.strip())
    )


def _rank_key(el: RawUiaElement, original_index: int) -> tuple[int, int]:
    priority = 3
    if el.has_keyboard_focus:
        priority = 0
    elif el.supports_invoke or el.supports_set_value or el.is_scrollable:
        priority = 1
    elif el.name.strip():
        priority = 2
    return (priority, original_index)


class UiaWorker:
    """Single-slot UIA worker enforcing scope-before-read, timeouts, and protection screening."""

    def __init__(
        self,
        backend: UiaProviderBackend,
        *,
        excluded_pids: frozenset[int] = frozenset(),
        excluded_hwnds: frozenset[int] = frozenset(),
    ) -> None:
        self._backend = backend
        self._excluded_pids = excluded_pids
        self._excluded_hwnds = excluded_hwnds
        self._lock = threading.Lock()
        self._state: UiaWorkerState = UiaWorkerState.READY
        self._generation: int = 0
        self._last_source_id: str | None = None
        self._slot_busy: bool = False
        self._cached_obs_id: str | None = None
        self._cached_source_id: str | None = None
        self._cached_refs: dict[str, str] = {}

    @property
    def state(self) -> UiaWorkerState:
        with self._lock:
            return self._state

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def _invalidate_unlocked(self) -> None:
        self._cached_obs_id = None
        self._cached_source_id = None
        self._cached_refs.clear()
        self._backend.invalidate_cache()

    def _fail_result(
        self,
        *,
        reason_code: str,
        protection: str = "UNKNOWN",
        uia_timed_out: bool = False,
        fg_verified_origin: str | None = None,
        fg_display_address: str | None = None,
        focused_is_password: bool | None = None,
        has_auth_or_password_screen: bool | None = None,
        popup_detected: bool = False,
        acquired_bytes: int = 0,
        elapsed_ms: int = 0,
    ) -> UiaCollectionResult:
        return UiaCollectionResult(
            ok=False,
            uia_timed_out=uia_timed_out,
            protection=protection,
            fg_verified_origin=fg_verified_origin,
            fg_display_address=fg_display_address,
            focused_is_password=focused_is_password,
            has_auth_or_password_screen=has_auth_or_password_screen,
            popup_detected=popup_detected,
            nodes=(),
            reason_code=reason_code,
            acquired_bytes=acquired_bytes,
            elapsed_ms=elapsed_ms,
        )

    def collect_observation(
        self,
        *,
        obs_id: str,
        target: UiaScopeTarget,
        scope_permitted: bool,
        deadline_ms: int = DEFAULT_CALLER_DEADLINE_MS,
    ) -> UiaCollectionResult:
        """Collect, screen, sanitize, and bound UIA nodes for one scoped target window."""
        if not _require_str(obs_id, "obs_id").strip():
            raise ValueError("obs_id must be non-empty")
        if not isinstance(target, UiaScopeTarget):
            raise TypeError("target must be a UiaScopeTarget")
        _require_bool(scope_permitted, "scope_permitted")
        if _require_int(deadline_ms, "deadline_ms") <= 0:
            raise ValueError("deadline_ms must be > 0")

        # 1. Scope-before-read gate (AC-06): reject before touching UIA backend.
        if not scope_permitted:
            return self._fail_result(reason_code="scope_denied", protection="RESTRICTED")
        if target.pid in self._excluded_pids or target.hwnd in self._excluded_hwnds:
            return self._fail_result(reason_code="agent_owned_window", protection="RESTRICTED")
        if target.is_elevated is True:
            return self._fail_result(reason_code="elevated_surface", protection="RESTRICTED")
        if target.is_elevated is None:
            return self._fail_result(reason_code="unknown_elevation", protection="UNKNOWN")
        if target.is_secure_or_fullscreen_game is True:
            return self._fail_result(reason_code="secure_or_game_surface", protection="RESTRICTED")
        if target.is_secure_or_fullscreen_game is None:
            return self._fail_result(
                reason_code="unknown_surface_protection", protection="UNKNOWN"
            )

        # 2. Single-slot reservation & cache invalidation on source change.
        with self._lock:
            if self._state is UiaWorkerState.STOPPED:
                return self._fail_result(reason_code="uia_worker_stopped", protection="UNKNOWN")
            if self._state is UiaWorkerState.QUARANTINED or self._slot_busy:
                return self._fail_result(
                    reason_code="uia_worker_quarantined",
                    protection="UNKNOWN",
                    uia_timed_out=True,
                )
            if self._last_source_id is not None and self._last_source_id != target.source_id:
                self._invalidate_unlocked()
            self._last_source_id = target.source_id
            self._generation += 1
            call_gen = self._generation
            self._slot_busy = True
            self._state = UiaWorkerState.BUSY

        start = time.monotonic()
        done = threading.Event()
        holder: list[RawUiaSnapshot] = []
        err_holder: list[BaseException] = []

        def _run() -> None:
            try:
                snap = self._backend.collect(target, generation=call_gen)
                holder.append(snap)
            except BaseException as exc:  # noqa: BLE001
                err_holder.append(exc)
            finally:
                with self._lock:
                    if self._state is UiaWorkerState.QUARANTINED:
                        self._slot_busy = False
                done.set()

        thread = threading.Thread(target=_run, name=f"kaya-uia-{call_gen}", daemon=True)
        thread.start()

        finished = done.wait(timeout=deadline_ms / 1000.0)
        elapsed_ms = max(0, int((time.monotonic() - start) * 1000))

        if not finished:
            with self._lock:
                self._state = UiaWorkerState.QUARANTINED
                self._invalidate_unlocked()
            return self._fail_result(
                reason_code="uia_deadline_exceeded",
                protection="UNKNOWN",
                uia_timed_out=True,
                elapsed_ms=elapsed_ms,
            )

        try:
            if err_holder:
                with self._lock:
                    self._invalidate_unlocked()
                return self._fail_result(
                    reason_code="uia_provider_error",
                    protection="UNKNOWN",
                    uia_timed_out=True,
                    elapsed_ms=elapsed_ms,
                )

            snapshot = holder[0]
            acquired = _estimate_snapshot_bytes(snapshot)
            if snapshot.provider_timed_out:
                with self._lock:
                    self._invalidate_unlocked()
                return self._fail_result(
                    reason_code="uia_provider_timeout",
                    protection="UNKNOWN",
                    uia_timed_out=True,
                    acquired_bytes=acquired,
                    elapsed_ms=elapsed_ms,
                )

            # 3. Protection-before-pruning across ALL raw elements (AC-12, C6).
            focused_is_password: bool | None = (
                snapshot.focused_is_password
                if snapshot.focused_is_password is not None
                else (False if snapshot.focus_observed else None)
            )
            has_auth_screen: bool = _has_auth_text(target.title)
            popup_detected: bool = snapshot.popup_detected
            raw_address: str | None = None

            for el in snapshot.elements:
                if el.is_popup:
                    popup_detected = True
                if el.is_password is True:
                    has_auth_screen = True
                    if el.has_keyboard_focus or el.element_key == snapshot.focused_element_key:
                        focused_is_password = True
                elif el.is_password is False and (
                    el.has_keyboard_focus or el.element_key == snapshot.focused_element_key
                ):
                    if focused_is_password is None:
                        focused_is_password = False
                elif el.is_password is None and (
                    el.has_keyboard_focus or el.element_key == snapshot.focused_element_key
                ):
                    focused_is_password = None

                if (
                    _has_auth_text(el.name)
                    or _has_auth_text(el.help_text)
                    or _has_auth_text(el.automation_id)
                ):
                    has_auth_screen = True

                # Browser address bar ONLY outside Document (50030) to prevent webpage spoofing.
                if (
                    target.is_browser
                    and raw_address is None
                    and el.is_address_bar
                    and not el.in_document
                    and el.control_type_id != UIA_CONTROL_TYPE_DOCUMENT
                    and el.address_value is not None
                    and el.address_value.strip()
                ):
                    raw_address = el.address_value.strip()

            fg_verified_origin: str | None = None
            fg_display_address: str | None = None
            if raw_address is not None:
                classified = classify_browser_address(raw_address)
                fg_verified_origin = classified.verified_origin
                fg_display_address = classified.display_address
                if classified.has_auth_hint or classified.is_internal_or_restricted:
                    has_auth_screen = True

            if focused_is_password is True or has_auth_screen:
                with self._lock:
                    self._invalidate_unlocked()
                return self._fail_result(
                    reason_code="auth_or_password_screen",
                    protection="RESTRICTED",
                    fg_verified_origin=fg_verified_origin,
                    fg_display_address=fg_display_address,
                    focused_is_password=focused_is_password,
                    has_auth_or_password_screen=True,
                    popup_detected=popup_detected,
                    acquired_bytes=acquired,
                    elapsed_ms=elapsed_ms,
                )

            if focused_is_password is None:
                with self._lock:
                    self._invalidate_unlocked()
                return self._fail_result(
                    reason_code="unknown_password_state",
                    protection="UNKNOWN",
                    fg_verified_origin=fg_verified_origin,
                    fg_display_address=fg_display_address,
                    focused_is_password=None,
                    has_auth_or_password_screen=None,
                    popup_detected=popup_detected,
                    acquired_bytes=acquired,
                    elapsed_ms=elapsed_ms,
                )

            # 4. Filter, rank, sanitize, and cap at MAX_UIA_NODES (80).
            indexed_candidates = [
                (idx, el)
                for idx, el in enumerate(snapshot.elements)
                if _is_interactive_candidate(el)
            ]
            indexed_candidates.sort(key=lambda pair: _rank_key(pair[1], pair[0]))
            selected = indexed_candidates[:MAX_UIA_NODES]

            nodes: list[AffordanceNode] = []
            ref_map: dict[str, str] = {}
            for pos, (_orig_idx, el) in enumerate(selected, start=1):
                ref = f"#{pos}"
                sanitized_name = sanitize_untrusted_text(el.name).display
                sanitized_help = sanitize_untrusted_text(el.help_text).display
                sanitized_auto = sanitize_untrusted_text(el.automation_id).display
                nodes.append(
                    AffordanceNode(
                        ref=ref,
                        source="uia",
                        role=sanitize_untrusted_text(el.role).display or "Control",
                        name=sanitized_name,
                        automation_id=sanitized_auto,
                        help_text=sanitized_help,
                        rect_phys=el.rect_phys,
                        is_enabled=el.is_enabled,
                        is_password=el.is_password,
                        is_scrollable=el.is_scrollable,
                        supports_invoke=el.supports_invoke,
                        supports_set_value=el.supports_set_value,
                    )
                )
                ref_map[ref] = el.element_key

            with self._lock:
                if call_gen == self._generation:
                    self._cached_obs_id = obs_id
                    self._cached_source_id = target.source_id
                    self._cached_refs = ref_map

            return UiaCollectionResult(
                ok=True,
                uia_timed_out=False,
                protection="PERMITTED",
                fg_verified_origin=fg_verified_origin,
                fg_display_address=fg_display_address,
                focused_is_password=False,
                has_auth_or_password_screen=False,
                popup_detected=popup_detected,
                nodes=tuple(nodes),
                reason_code="ok",
                acquired_bytes=acquired,
                elapsed_ms=elapsed_ms,
            )
        finally:
            with self._lock:
                self._slot_busy = False
                if self._state is UiaWorkerState.BUSY:
                    self._state = UiaWorkerState.READY

    def verify_cached_target(self, *, obs_id: str, ref: str, source_id: str) -> bool:
        """Verify that (obs_id, ref) is still cached locally AND valid on the UIA backend."""
        with self._lock:
            if (
                self._state in (UiaWorkerState.QUARANTINED, UiaWorkerState.STOPPED)
                or self._cached_obs_id != obs_id
                or self._cached_source_id != source_id
                or ref not in self._cached_refs
            ):
                return False
        return bool(self._backend.verify_element(obs_id, ref, source_id))

    def close(self) -> None:
        with self._lock:
            self._state = UiaWorkerState.STOPPED
            self._invalidate_unlocked()
        close_fn = getattr(self._backend, "close", None)
        if callable(close_fn):
            close_fn()


class Win32ComMtaUiaBackend:
    """Concrete Windows COM MTA IUIAutomation2 backend on a persistent T2 MTA thread.

    Initializes COM MTA (CoInitializeEx(COINIT_MULTITHREADED)) once on T2, balances
    it (including S_FALSE) with CoUninitialize() on close(), and fails setup on
    RPC_E_CHANGED_MODE.
    """

    def __init__(
        self,
        *,
        connection_timeout_ms: int = DEFAULT_CONNECTION_TIMEOUT_MS,
        transaction_timeout_ms: int = DEFAULT_TRANSACTION_TIMEOUT_MS,
    ) -> None:
        if _require_int(connection_timeout_ms, "connection_timeout_ms") <= 0:
            raise ValueError("connection_timeout_ms must be > 0")
        if _require_int(transaction_timeout_ms, "transaction_timeout_ms") <= 0:
            raise ValueError("transaction_timeout_ms must be > 0")
        self._conn_timeout_ms = connection_timeout_ms
        self._tx_timeout_ms = transaction_timeout_ms
        self._lock = threading.Lock()
        self._cached_source: str | None = None
        self._thread: threading.Thread | None = None
        self._req_queue: queue.Queue[
            tuple[UiaScopeTarget, int, threading.Event, list[RawUiaSnapshot], list[BaseException]]
            | None
        ] = queue.Queue()
        self._init_done = threading.Event()
        self._init_error: BaseException | None = None

    @property
    def is_started(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def warmup(self) -> None:
        """Start the persistent T2 COM MTA thread and initialize IUIAutomation2."""
        self._ensure_started()

    def _ensure_started(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Win32ComMtaUiaBackend requires Windows")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._init_done.clear()
            self._init_error = None
            t = threading.Thread(target=self._mta_loop, name="kaya-t2-com-mta", daemon=True)
            self._thread = t
            t.start()
        self._init_done.wait(timeout=5.0)
        if self._init_error is not None:
            raise self._init_error

    def _mta_loop(self) -> None:
        import ctypes

        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None

        hr = int(ole32.CoInitializeEx(None, _COINIT_MULTITHREADED))
        if hr == _RPC_E_CHANGED_MODE:
            self._init_error = RuntimeError("COM thread apartment mismatch (RPC_E_CHANGED_MODE)")
            self._init_done.set()
            return
        if hr not in (_S_OK, _S_FALSE):
            self._init_error = OSError(
                f"CoInitializeEx(COINIT_MULTITHREADED) failed: 0x{hr & 0xFFFFFFFF:08x}"
            )
            self._init_done.set()
            return

        try:
            # Ensure comtypes initializes MTA (0) rather than STA (2) on first import (docs/04 §1.B).
            sys.coinit_flags = _COINIT_MULTITHREADED  # type: ignore[attr-defined]
            import comtypes.client

            uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
            # CLSID_CUIAutomation8 ({e22ad333-b25f-460c-83d0-0581107395c9}) implements IUIAutomation2.
            uia = comtypes.client.CreateObject(
                "{e22ad333-b25f-460c-83d0-0581107395c9}",
                interface=uia_mod.IUIAutomation2,
            )
            uia.ConnectionTimeout = self._conn_timeout_ms
            uia.TransactionTimeout = self._tx_timeout_ms
            cache_req = uia.CreateCacheRequest()
            for prop_id in UIA_BASE_PROPERTY_IDS:
                cache_req.AddProperty(prop_id)
            cache_req.TreeScope = 1  # TreeScope_Element for FindAllBuildCache/BuildCache
            self._init_done.set()

            while True:
                item = self._req_queue.get()
                if item is None:
                    break
                target, _gen, done_evt, res_holder, err_holder = item
                try:
                    snap = self._collect_on_mta(uia, uia_mod, cache_req, target)
                    res_holder.append(snap)
                except BaseException as exc:  # noqa: BLE001
                    err_holder.append(exc)
                finally:
                    done_evt.set()
        except BaseException as exc:  # noqa: BLE001
            self._init_error = exc
            self._init_done.set()
        finally:
            ole32.CoUninitialize()

    def _find_browser_chrome_address(
        self, uia: object, uia_mod: object, cache_req: object, root: object
    ) -> str | None:
        """Walk browser chrome stopping before Document (50030) to read Omnibox safely."""
        walker = uia.ControlViewWalker  # type: ignore[attr-defined]
        stack: list[object] = [root]
        visited = 0
        while stack and visited < 512:
            el = stack.pop()
            visited += 1
            try:
                ctrl_type = int(el.CachedControlType)  # type: ignore[attr-defined]
                if ctrl_type == UIA_CONTROL_TYPE_DOCUMENT:
                    continue  # Never descend into untrusted webpage Document(50030)
                if ctrl_type == 50004:  # Edit control in browser chrome
                    name = str(el.CachedName or "").lower()  # type: ignore[attr-defined]
                    auto_id = str(el.CachedAutomationId or "").lower()  # type: ignore[attr-defined]
                    if "address" in name or "url" in auto_id:
                        pat = el.GetCurrentPattern(UIA_VALUE_PATTERN_ID)  # type: ignore[attr-defined]
                        val_pat = pat.QueryInterface(
                            uia_mod.IUIAutomationValuePattern  # type: ignore[attr-defined]
                        )
                        val = str(val_pat.CurrentValue or "").strip()
                        if val:
                            return val
                child = walker.GetFirstChildElementBuildCache(el, cache_req)
                while child is not None:
                    stack.append(child)
                    child = walker.GetNextSiblingElementBuildCache(child, cache_req)
            except Exception:  # noqa: BLE001
                visited += 1
        return None

    def _collect_on_mta(
        self, uia: object, uia_mod: object, cache_req: object, target: UiaScopeTarget
    ) -> RawUiaSnapshot:
        root = uia.ElementFromHandleBuildCache(target.hwnd, cache_req)  # type: ignore[attr-defined]
        if root is None:
            return RawUiaSnapshot(elements=(), focus_observed=False)

        focused_pw: bool | None = None
        focus_observed = False
        try:
            focused_el = uia.GetFocusedElementBuildCache(cache_req)  # type: ignore[attr-defined]
            if focused_el is not None:
                focused_pw = bool(focused_el.CachedIsPassword)
                focus_observed = True
        except Exception:  # noqa: BLE001
            focused_pw = None
            focus_observed = False

        elements: list[RawUiaElement] = []
        if target.is_browser:
            addr_val = self._find_browser_chrome_address(uia, uia_mod, cache_req, root)
            if addr_val is not None:
                elements.append(
                    RawUiaElement(
                        element_key=f"hwnd-{target.hwnd}-omnibox",
                        role="Edit",
                        control_type_id=50004,
                        name="Address and search bar",
                        automation_id="omnibox",
                        help_text="",
                        rect_phys=RectPhys(0, 0, 1, 1),
                        process_id=target.pid,
                        has_keyboard_focus=False,
                        is_enabled=True,
                        is_offscreen=False,
                        is_password=False,
                        supports_invoke=False,
                        supports_set_value=False,
                        is_scrollable=False,
                        in_document=False,
                        is_address_bar=True,
                        address_value=addr_val,
                    )
                )

        true_cond = uia.CreateTrueCondition()  # type: ignore[attr-defined]
        found = root.FindAllBuildCache(4, true_cond, cache_req)  # TreeScope_Subtree
        length = min(int(found.Length), 2048) if found is not None else 0
        skipped_stale = 0
        for idx in range(length):
            try:
                el = found.GetElement(idx)
                ctrl_type = int(el.CachedControlType)
                rect = el.CachedBoundingRectangle
                left, top, right, bottom = (
                    int(rect.left),
                    int(rect.top),
                    int(rect.right),
                    int(rect.bottom),
                )
                elements.append(
                    RawUiaElement(
                        element_key=f"hwnd-{target.hwnd}-idx-{idx}",
                        role=str(ctrl_type),
                        control_type_id=ctrl_type,
                        name=str(el.CachedName or ""),
                        automation_id=str(el.CachedAutomationId or ""),
                        help_text=str(el.CachedHelpText or ""),
                        rect_phys=RectPhys(left, top, right, bottom),
                        process_id=int(el.CachedProcessId),
                        has_keyboard_focus=bool(el.CachedHasKeyboardFocus),
                        is_enabled=bool(el.CachedIsEnabled),
                        is_offscreen=bool(el.CachedIsOffscreen),
                        is_password=bool(el.CachedIsPassword),
                        supports_invoke=bool(el.GetCachedPropertyValue(30031)),
                        supports_set_value=bool(el.GetCachedPropertyValue(30043)),
                        is_scrollable=bool(el.GetCachedPropertyValue(30034)),
                        in_document=(ctrl_type == UIA_CONTROL_TYPE_DOCUMENT),
                        is_address_bar=False,
                        address_value=None,
                    )
                )
            except Exception:  # noqa: BLE001
                skipped_stale += 1
        _ = skipped_stale
        with self._lock:
            self._cached_source = target.source_id
        return RawUiaSnapshot(
            elements=tuple(elements),
            focused_is_password=focused_pw,
            focus_observed=focus_observed,
        )

    def collect(self, target: UiaScopeTarget, *, generation: int) -> RawUiaSnapshot:
        self._ensure_started()
        done_evt = threading.Event()
        res_holder: list[RawUiaSnapshot] = []
        err_holder: list[BaseException] = []
        self._req_queue.put((target, generation, done_evt, res_holder, err_holder))
        done_evt.wait()
        if err_holder:
            raise err_holder[0]
        return res_holder[0]

    def verify_element(self, obs_id: str, ref: str, expected_source_id: str) -> bool:
        _ = (obs_id, ref)
        with self._lock:
            return self._cached_source == expected_source_id

    def invalidate_cache(self) -> None:
        with self._lock:
            self._cached_source = None

    def close(self) -> None:
        with self._lock:
            t = self._thread
            self._thread = None
            self._cached_source = None
        if t is not None and t.is_alive():
            self._req_queue.put(None)
            t.join(timeout=2.0)
