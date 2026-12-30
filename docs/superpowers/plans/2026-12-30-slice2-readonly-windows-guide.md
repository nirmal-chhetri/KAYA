# Slice 2 — Read-Only Windows Guide Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement Slice 2 (Read-only Windows Guide) — scoped Win32 perception (`UIA`, `WGC`, `WinRT OCR`, `Win32GuideOperator`), pure local-inference prompt/protocol/profile/conformal brain modules with an authenticated loopback adapter, passive mixed-DPI Guide overlay and ambient tray-first control pill, DPI-v2 entrypoint, and an integrated consenting Guide acceptance suite with zero OS input injection.

**Architecture:** Preserve the strict Slice 0–1 boundary invariant: `kaya/core`, `kaya/safety`, `kaya/brain`, `kaya/memory`, and `kaya/config.py` remain 100% stdlib-only and free of native/UI/network/process imports (`tests/unit/test_boundaries.py`), while `kaya/perception/`, `kaya/ui/`, `kaya/platform_win32.py`, and `kaya/inference_adapter.py` isolate Win32/COM/WGC/WinRT/PySide6/`httpx` behind pure, protocol-injected controllers importable under `python -B -S`. Guide mode (`ExecutionMode.GUIDE`) never receives an actuator, injects zero OS input (including cleanup), and fails closed on missing grants, detector loss, or display-affinity failure.

**Tech Stack:** Python 3.12 (`uv`), stdlib (`ctypes`, `dataclasses`, `hashlib`, `json`, `threading`, `unittest`), guarded Windows runtime adapters (`comtypes`, `windows-capture>=2.0.1`, `winrt-*`, `numpy`, `opencv-python-headless`, `PySide6-Essentials`, `httpx`), dev gates (`ruff`, `mypy --strict`, `pytest`, `unittest -B -S`).

**Spec:** `docs/11-system-and-subsystem-design.md` (§3–§7, Subsystems 3, 4, 7, 8), `docs/05-safety-and-security.md` (Layers 2, 4, 5, 7, T2/T3/T5/T6/T8/T11/T12), `docs/06-architecture-blueprint.md` (§2–§5), `docs/07-blind-spots-and-mitigations.md` (AC-05, AC-06, AC-12, AC-13, AC-14, AC-15, AC-16, AC-17, AC-21, AC-23, AC-25, AC-34), `docs/08-bottleneck-solutions.md` (§1–§4), `docs/13-engineering-and-verification.md`, and `AGENTS.md`.

## Global Constraints

- Product and package name is **KAYA** (`kaya/`); `python -B -S -m unittest discover -s tests/unit -v`, `ruff check kaya tests`, and `mypy --strict kaya tests` must all pass cleanly on Python 3.12.
- `tests/unit/test_boundaries.py` must stay intact and green: `kaya/core`, `kaya/safety`, `kaya/brain`, `kaya/memory`, and `kaya/config.py` must NEVER import `asyncio`, `comtypes`, `cryptography`, `ctypes`, `cv2`, `http`, `httpx`, `importlib`, `msgspec`, `numpy`, `pynvml`, `PySide6`, `send2trash`, `sherpa_onnx`, `socket`, `sounddevice`, `subprocess`, `urllib`, `windows_capture`, `winrt`, or `kaya.{platform_win32,supervisor,watchdog}`.
- Default offline tests (`tests/unit`, `tests/replay`) use synthetic data only: zero live input injection, zero live capture, zero audio, zero model launches, zero network downloads, zero system preference edits.
- Guide mode (`ExecutionMode.GUIDE`) is strictly observer-only: zero actuator attachment, zero OS inputs, zero cleanup injection, zero file enumeration, zero frame recall.
- Scope-before-read (AC-06): never read UI text, titles, addresses, selections, or pixels from ungranted, prohibited, elevated, secure-desktop, fullscreen-game, unknown, or agent-owned windows; missing required evidence stays `UNKNOWN`.
- Protection-before-pruning (AC-12, AC-14): detect password/auth/sensitive indicators across ALL raw UIA nodes and ALL raw OCR words before capping to `MAX_UIA_NODES = 80` or `MAX_OCR_NODES = 100`.
- Browser origin split (`docs/11 §3.2`): `fg_verified_origin` holds only validated complete origins; scheme-less Omnibox text goes strictly to `fg_display_address` (restriction-only, never grants trust or `open`).
- Inference boundary (AC-16, AC-21, AC-23): `127.0.0.1` loopback only, per-session Bearer token, `trust_env=False`, `follow_redirects=False`, omit `--no-mlock` on `b13721`, reject `-fa off` with quantized `-ctv q8_0`, reject images on CPU-only `0.8B`, select conservative CPU profile on `UNKNOWN` power.
- Ambient tray-first UX (`docs/11 Subsystem 7`): `0` pixels rendered when idle; non-activating (`WS_EX_NOACTIVATE`) bottom-right micro-sliver when summoned; quiet 2 px Guide outline retiring immediately on user click; stationary bottom-right approval card never moved under cursor; read-back verification of `WDA_EXCLUDEFROMCAPTURE` on both overlay and pill HWNDs.
- Default persistence (`docs/05 Layer 7`): zero application-written plaintext capture artifacts (`written_bytes == 0`).

## Review Focus

1. **Post-cap sensitive evidence & scheme-less Omnibox:** A password field at UIA node #85, an OTP word at OCR token #105, or a scheme-less browser Omnibox `login.bank.example/2fa` must set `has_auth_or_password_screen = True` / `fg_display_address` (with `fg_verified_origin = None`) before pruning, blocking publication. *(Pinned in Tasks 2, 4, 5, 10.)*
2. **Late callbacks, slot exhaustion & HWND close:** A UIA call exceeding 250 ms, dense OCR arriving after its remaining 220–250 ms deadline, or a WGC frame arriving while both owned slots are borrowed or after HWND close/resize must be discarded without corrupting borrowed slots or leaking stale cross-window content. *(Pinned in Tasks 2, 3, 4, 5.)*
3. **Negative-origin mixed-DPI monitors & signed `WM_NCHITTEST`:** Secondary monitor at `[-1920, 0) @ 100%` beside primary `[0, 1920) @ 125%` must decode negative 16-bit signed hit-test coordinates accurately and split cross-monitor Guide highlights with 0 px alignment drift. *(Pinned in Tasks 1, 9, 10.)*
4. **Silent display-affinity loss & Guide-click approval confusion:** A failed `SetWindowDisplayAffinity` read-back (or loss after DPI change/handle recreation) must suspend WGC capture; a Guide click, held press across card replacement, release outside button, or stale/reordered event must never be accepted as approval. *(Pinned in Tasks 1, 3, 5, 9.)*
5. **Prompt budget overflow, template forgery & invalid server profile flags:** Compaction must never evict grants/revocations/unresolved operations; overflow must raise before sending; untrusted UI/OCR delimiters must be stripped; `-fa off` + `-ctv q8_0` and image requests on CPU `0.8B` must fail closed. *(Pinned in Tasks 6, 7, 8.)*

---

### Task 1: Win32 DPI-v2, Power, DWM Bounds, Display Affinity & Hit-Test Helpers

**Files:**
- Modify: `kaya/platform_win32.py`
- Test: `tests/unit/test_platform_win32_slice2.py`

**Interfaces:**
- Consumes: `kaya.core.schemas.RectPhys`
- Produces (from `kaya.platform_win32`):
  - Constants: `WDA_NONE = 0x00000000`, `WDA_EXCLUDEFROMCAPTURE = 0x00000011`, `DWMWA_EXTENDED_FRAME_BOUNDS = 9`, `DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4`
  - `PowerSource(StrEnum)`: `AC`, `BATTERY`, `UNKNOWN`
  - `DpiAwarenessResult(frozen=True, slots=True)`: `ok: bool`, `per_monitor_v2: bool`, `reason: str`
  - `decode_wm_nchittest_lparam(lparam: int) -> tuple[int, int]`
  - `classify_power_status(ac_line_status: int | None) -> PowerSource`
  - `enable_per_monitor_dpi_v2() -> DpiAwarenessResult`
  - `sample_power_status() -> PowerSource`
  - `query_window_dwm_bounds(hwnd: int) -> RectPhys | None`
  - `query_window_display_affinity(hwnd: int) -> int | None`
  - `set_and_verify_display_affinity(hwnd: int, affinity: int = WDA_EXCLUDEFROMCAPTURE) -> bool`

- [ ] **Step 1: Write the failing test in `tests/unit/test_platform_win32_slice2.py`**

```python
import unittest
from kaya.platform_win32 import (
    DpiAwarenessResult,
    PowerSource,
    WDA_EXCLUDEFROMCAPTURE,
    classify_power_status,
    decode_wm_nchittest_lparam,
    query_window_display_affinity,
    query_window_dwm_bounds,
    set_and_verify_display_affinity,
)

class PlatformWin32Slice2Tests(unittest.TestCase):
    def test_decode_wm_nchittest_signed_negative_coordinates(self) -> None:
        # x = -100 (0xFF9C), y = -25 (0xFFE7) packed as (low16=x, high16=y)
        lparam = ((0xFFE7 & 0xFFFF) << 16) | (0xFF9C & 0xFFFF)
        self.assertEqual(decode_wm_nchittest_lparam(lparam), (-100, -25))
        self.assertEqual(decode_wm_nchittest_lparam((500 << 16) | 1920), (1920, 500))
        with self.assertRaises(TypeError):
            decode_wm_nchittest_lparam(True)  # type: ignore[arg-type]

    def test_classify_power_status_conservative_unknown(self) -> None:
        self.assertIs(classify_power_status(1), PowerSource.AC)
        self.assertIs(classify_power_status(0), PowerSource.BATTERY)
        self.assertIs(classify_power_status(255), PowerSource.UNKNOWN)
        self.assertIs(classify_power_status(None), PowerSource.UNKNOWN)
        self.assertIs(classify_power_status(42), PowerSource.UNKNOWN)

    def test_invalid_hwnd_fails_closed_without_os_side_effects(self) -> None:
        self.assertIsNone(query_window_dwm_bounds(0))
        self.assertIsNone(query_window_dwm_bounds(-1))
        self.assertIsNone(query_window_display_affinity(0))
        self.assertFalse(set_and_verify_display_affinity(0, WDA_EXCLUDEFROMCAPTURE))

    def test_dpi_result_invariants(self) -> None:
        res = DpiAwarenessResult(ok=True, per_monitor_v2=True, reason="ok")
        self.assertTrue(res.ok and res.per_monitor_v2)
        with self.assertRaises(ValueError):
            DpiAwarenessResult(ok=True, per_monitor_v2=False, reason="ok")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_platform_win32_slice2 -v`
Expected: FAIL with `ImportError` for the new symbols.

- [ ] **Step 3: Implement the new helpers in `kaya/platform_win32.py`**

Add pure stdlib helpers (`PowerSource`, `DpiAwarenessResult`, `decode_wm_nchittest_lparam`, `classify_power_status`) at module top and Win32 `ctypes` bindings (`user32`, `dwmapi`, `kernel32.GetSystemPowerStatus`) with explicit `argtypes`/`restype` inside `if sys.platform == "win32":` (with safe non-Windows fallbacks). Validate `hwnd > 0` before calling any Win32 API. For `set_and_verify_display_affinity`, call `SetWindowDisplayAffinity`, then call `GetWindowDisplayAffinity`, returning `True` only when both succeed and read-back equals `affinity`. Keep all existing memory telemetry untouched and keep NVML/CUDA/DXGI out of this module.

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add kaya/platform_win32.py tests/unit/test_platform_win32_slice2.py
git commit -m "feat(slice2): add Win32 DPI-v2, power, DWM, display affinity, and signed hit-test helpers"
```

---

### Task 2: Isolated COM MTA UIA Worker & Protection-Before-Pruning Pipeline

**Files:**
- Create: `kaya/perception/win32_uia.py`
- Test: `tests/unit/test_win32_uia.py`

**Interfaces:**
- Consumes: `kaya.core.schemas` (`AffordanceNode`, `MAX_UIA_NODES`, `RectPhys`), `kaya.safety.sanitizer` (`classify_browser_address`, `sanitize_untrusted_text`)
- Produces (from `kaya.perception.win32_uia`):
  - `UIA_BASE_PROPERTY_IDS: tuple[int, ...]` — exact 13 IDs `(30005, 30011, 30013, 30003, 30001, 30002, 30008, 30010, 30022, 30019, 30031, 30043, 30034)`
  - `UIA_CONTROL_TYPE_DOCUMENT = 50030`, `UIA_VALUE_PATTERN_ID = 10002`, `DEFAULT_CONNECTION_TIMEOUT_MS = 250`, `DEFAULT_TRANSACTION_TIMEOUT_MS = 400`, `DEFAULT_CALLER_DEADLINE_MS = 250`
  - `UiaWorkerState(StrEnum)`: `READY`, `BUSY`, `QUARANTINED`, `STOPPED`
  - `UiaScopeTarget(frozen=True, slots=True)`: `hwnd: int`, `pid: int`, `exe: str`, `title: str`, `source_id: str`, `is_elevated: bool | None`, `is_secure_or_fullscreen_game: bool | None`, `is_browser: bool = False`
  - `RawUiaElement(frozen=True, slots=True)`: `element_key: str`, `role: str`, `control_type_id: int`, `name: str`, `automation_id: str`, `help_text: str`, `rect_phys: RectPhys`, `process_id: int`, `has_keyboard_focus: bool`, `is_enabled: bool | None`, `is_offscreen: bool`, `is_password: bool | None`, `supports_invoke: bool`, `supports_set_value: bool`, `is_scrollable: bool`, `is_popup: bool = False`, `in_document: bool = False`, `is_address_bar: bool = False`, `address_value: str | None = None`
  - `RawUiaSnapshot(frozen=True, slots=True)`: `elements: tuple[RawUiaElement, ...]`, `focused_element_key: str | None = None`, `popup_detected: bool = False`, `provider_timed_out: bool = False`
  - `UiaCollectionResult(frozen=True, slots=True)`: `ok: bool`, `uia_timed_out: bool`, `protection: str`, `fg_verified_origin: str | None`, `fg_display_address: str | None`, `focused_is_password: bool | None`, `has_auth_or_password_screen: bool | None`, `popup_detected: bool`, `nodes: tuple[AffordanceNode, ...]`, `reason_code: str`, `acquired_bytes: int`
  - `UiaProviderBackend(Protocol)`: `collect(self, target: UiaScopeTarget, *, generation: int) -> RawUiaSnapshot`, `verify_element(self, obs_id: str, ref: str, expected_source_id: str) -> bool`, `invalidate_cache(self) -> None`
  - `UiaWorker`: `collect_observation(self, *, obs_id: str, target: UiaScopeTarget, scope_permitted: bool, deadline_ms: int = 250) -> UiaCollectionResult`, `verify_cached_target(self, *, obs_id: str, ref: str, source_id: str) -> bool`, `state -> UiaWorkerState`, `generation -> int`, `close() -> None`
  - `Win32ComMtaUiaBackend`: concrete COM MTA backend (lazy `comtypes` inside worker thread only; explicit `CoInitializeEx(0)` + balanced `CoUninitialize()` including `S_FALSE`; fails setup on `RPC_E_CHANGED_MODE`; sets `IUIAutomation2` 250 ms/400 ms timeouts; uses `GetCurrentPattern(10002).QueryInterface(IUIAutomationValuePattern)` for browser chrome address bar outside `Document (50030)`).

- [ ] **Step 1: Write the failing test in `tests/unit/test_win32_uia.py`**

Test assertions to pin:
1. `UIA_BASE_PROPERTY_IDS` contains all 13 exact SDK IDs (including `30034` for Scroll, NOT `30037`).
2. **Scope-before-read (AC-06):** `scope_permitted=False`, agent-owned `pid`/`hwnd` exclusion, `is_elevated=True`, `is_secure_or_fullscreen_game=True`, or `is_elevated=None` never calls `backend.collect(...)` (`calls == 0`, `acquired_bytes == 0`, `nodes == ()`).
3. **Protection-before-pruning (AC-12, Review Focus #1):** A snapshot with 90 elements where element #85 has `is_password=True` (or auth dialog text) still caps emitted `nodes` at `80` (`#1..#80`) AND sets `has_auth_or_password_screen=True`, `protection="RESTRICTED"`, returning `nodes == ()` (zero unscreened content published).
4. **Browser Omnibox origin split (`docs/11 §3.2`):**
   - Scheme-less `login.bank.example/2fa` outside `Document (50030)` -> `fg_verified_origin=None`, `fg_display_address="login.bank.example/2fa"`, `has_auth_or_password_screen=True`, `protection="RESTRICTED"`.
   - Complete `https://docs.example.org/guide` outside `Document (50030)` -> `fg_verified_origin="https://docs.example.org"`, `fg_display_address="https://docs.example.org/guide"`.
   - An element inside `Document (50030)` claiming `is_address_bar=True` is ignored (cannot spoof browser chrome address!).
5. **Single-slot timeout & quarantine (Review Focus #2):** A backend blocking past `deadline_ms=50` returns `ok=False`, `uia_timed_out=True`, `protection="UNKNOWN"`, discards the late result, refuses concurrent admission while stuck (`UiaWorkerState.QUARANTINED`), and invalidates the `(obs_id, ref)` cache on source or generation change.
6. **Element sanitization & clickable parents:** Sanitized display text strips chat-template tokens (`<|im_start|>user`), retains clickable parent controls & scrollable/editable capabilities, assigns canonical `#1..#80` refs, and drops offscreen/zero-area nodes unless focused/password.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_win32_uia -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'kaya.perception.win32_uia'`.

- [ ] **Step 3: Implement `kaya/perception/win32_uia.py`**

Implement the pure dataclasses, `UiaProviderBackend` Protocol, `UiaWorker` (using `threading.Thread` / `threading.Event` single-slot reservation so it runs cleanly under `python -B -S` with zero third-party imports), protection-before-pruning scanner, browser chrome address extractor, and guarded `Win32ComMtaUiaBackend` (imported lazily only when instantiated on `win32`).

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add kaya/perception/win32_uia.py tests/unit/test_win32_uia.py
git commit -m "feat(slice2): add isolated COM MTA UIA worker with scope and protection-before-pruning"
```

---

### Task 3: Non-Blocking Per-HWND WGC Frame-Slot Pool & ZoomClick Crop

**Files:**
- Create: `kaya/perception/win32_vision.py`
- Test: `tests/unit/test_win32_vision.py`

**Interfaces:**
- Consumes: `kaya.core.schemas.RectPhys`, `kaya.core.coords` (`LetterboxTransform`, `ZoomCrop`, `compute_zoom_crop`, `derive_content_rect_phys`)
- Produces (from `kaya.perception.win32_vision`):
  - Constants: `SLOT_COUNT = 2`, `MAX_CAPTURE_WIDTH = 3840`, `MAX_CAPTURE_HEIGHT = 2160`, `MAX_TOTAL_POOL_BYTES = 67_108_864` (64 MiB), `TARGET_VISION_WIDTH = 1280`, `TARGET_VISION_HEIGHT = 720`
  - `VisionState(StrEnum)`: `IDLE`, `CAPTURING`, `SUSPENDED`
  - `RawCapturedFrame(frozen=True, slots=True)`: `hwnd: int`, `source_id: str`, `generation: int`, `sequence: int`, `captured_qpc: int`, `origin_phys: tuple[int, int]`, `content_width: int`, `content_height: int`, `buffer_width: int`, `buffer_height: int`, `pitch: int`, `pixel_format: str`, `bgra_bytes: bytes`
  - `FrameLease(frozen=True, slots=True)`: `lease_id: str`, `slot_index: int`, `source_id: str`, `hwnd: int`, `generation: int`, `sequence: int`, `captured_qpc: int`, `content_rect_phys: RectPhys`, `width: int`, `height: int`, `pitch: int`, `pixel_format: str`, `transform: LetterboxTransform`, `thumb_160x90_hash: int`
  - `ZoomCropBuffer(frozen=True, slots=True)`: `crop: ZoomCrop`, `width: int`, `height: int`, `bgra_bytes: bytes`
  - `WgcBackend(Protocol)`: `start_window_capture(self, hwnd: int, generation: int, on_frame: Callable[[RawCapturedFrame], None]) -> None`, `stop_capture(self, *, timeout_ms: int = 500) -> bool`
  - `OwnedFramePool`: `publish_frame(self, frame: RawCapturedFrame, *, dwm_bounds_phys: RectPhys, max_edge_delta_px: int = 0) -> FrameLease | None`, `acquire_latest(self, *, expected_source_id: str, expected_generation: int) -> FrameLease | None`, `read_leased_bytes(self, lease_id: str) -> bytes`, `extract_zoom_crop(self, lease_id: str, *, x_phys: int, y_phys: int) -> ZoomCropBuffer`, `release_lease(self, lease_id: str) -> None`, `revoke_all(self) -> None`, `stats -> FramePoolStats`
  - `VisionSessionManager`: `start_session(self, *, hwnd: int, source_id: str, dwm_bounds_phys: RectPhys, scope_permitted: bool, hud_excluded_verified: bool) -> int`, `on_native_frame(self, frame: RawCapturedFrame) -> FrameLease | None`, `acquire_frame(self, *, source_id: str) -> FrameLease | None`, `stop_session(self, *, timeout_ms: int = 500) -> bool`, `state -> VisionState`, `generation -> int`
  - `Win32WgcBackend`: concrete `windows-capture>=2.0.1` per-HWND adapter (lazy import on `win32`).

- [ ] **Step 1: Write the failing test in `tests/unit/test_win32_vision.py`**

Test assertions to pin:
1. **Scope & HUD-exclusion gate (AC-06, Review Focus #4):** `start_session` rejects `scope_permitted=False` or `hud_excluded_verified=False` without calling `backend.start_window_capture(...)`; no silent full-monitor fallback.
2. **ContentSize / pitch / format / DWM cross-check (AC-13):** Rejects `content_width != buffer_width`, invalid `pitch < width * 4`, unsupported pixel format (non-`BGRA8`), oversized frame exceeding `MAX_TOTAL_POOL_BYTES`, or DWM mismatch beyond `max_edge_delta_px`.
3. **Borrowed-slot protection & drop-on-full (AC-13, Review Focus #2):** Pin both slots (2 active leases), deliver 3 incoming frames -> all 3 dropped (`dropped_while_borrowed == 3`), neither leased buffer overwritten; releasing one slot allows next frame publication.
4. **Stale generation / HWND close / teardown timeout:** After `stop_session()` or switching HWND (incrementing `generation`), late callbacks from the old generation are ignored (`stale_dropped >= 1`), revoked leases cannot be read (`KeyError` / `ValueError`), owned slot bytes are zeroed once last consumer releases, and a hung `stop_capture()` returning `False` transitions `VisionSessionManager.state` to `VisionState.SUSPENDED` blocking further capture.
5. **ZoomClick local buffer slice (`docs/11 §3.1 #6`):** Given a window at negative origin `(-800, 100, -400, 500)` (`400x400`) and rough point `(-600, 300)`, `extract_zoom_crop` slices exact buffer-local `BGRA` pixels (`384x384` or clamped on small `120x80` window) matching the expected byte pattern, and preserves `LetterboxTransform` for 720p aspect-ratio scaling.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_win32_vision -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `kaya/perception/win32_vision.py`**

Implement `OwnedFramePool` (pure Python `bytearray` double-buffer with `threading.Lock`, explicit refcounts/lease IDs, zero-on-release of revoked/retired buffers, deterministic `compute_letterbox_720p` and `compute_thumb_160x90_hash` in pure stdlib so `-S` tests work without numpy/cv2), `VisionSessionManager`, and lazy `Win32WgcBackend`.

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add kaya/perception/win32_vision.py tests/unit/test_win32_vision.py
git commit -m "feat(slice2): add non-blocking per-HWND WGC frame pool and ZoomClick crop"
```

---

### Task 4: Hardened 1080p WinRT OCR & UIA IoU Deduplicator

**Files:**
- Create: `kaya/perception/win32_ocr.py`
- Test: `tests/unit/test_win32_ocr.py`

**Interfaces:**
- Consumes: `kaya.core.schemas` (`AffordanceNode`, `MAX_OCR_NODES`, `RectPhys`), `kaya.safety.sanitizer` (`sanitize_untrusted_text`)
- Produces (from `kaya.perception.win32_ocr`):
  - Constants: `DEFAULT_OCR_DEADLINE_MS = 220`, `MAX_OCR_DEADLINE_MS = 250`, `DEFAULT_UIA_IOU_THRESHOLD = 0.5`
  - `OcrAvailability(StrEnum)`: `READY`, `NO_PACKAGE_IDENTITY`, `MISSING_LANGUAGE`, `UNSUPPORTED_DIMENSION`, `ACTIVATION_FAILED`
  - `OcrCapabilityReport(frozen=True, slots=True)`: `availability: OcrAvailability`, `languages: tuple[str, ...]`, `max_image_dimension: int`, `detail: str = ""`
  - `RawOcrWord(frozen=True, slots=True)`: `text: str`, `rect_phys: RectPhys`, `confidence: float | None = None`
  - `OcrRunResult(frozen=True, slots=True)`: `ok: bool`, `available: bool`, `timed_out: bool`, `has_auth_or_password_screen: bool | None`, `nodes: tuple[AffordanceNode, ...]`, `raw_word_count: int`, `deduped_count: int`, `elapsed_ms: int`, `reason_code: str`
  - `OcrEngineBackend(Protocol)`: `probe_capabilities(self) -> OcrCapabilityReport`, `recognize(self, bgra_bytes: bytes, *, width: int, height: int, origin_phys: tuple[int, int]) -> tuple[RawOcrWord, ...]`
  - `compute_rect_iou(a: RectPhys, b: RectPhys) -> float`
  - `OcrPipeline`: `probe(self) -> OcrCapabilityReport`, `run_ocr(self, *, bgra_bytes: bytes, width: int, height: int, origin_phys: tuple[int, int], uia_nodes: Sequence[AffordanceNode], remaining_budget_ms: int = 220, scope_permitted: bool = True) -> OcrRunResult`
  - `WinRtOcrBackend`: concrete WinRT `OcrEngine` adapter (lazy `winrt` import on `win32`; always closes `SoftwareBitmap` in `finally`).

- [ ] **Step 1: Write the failing test in `tests/unit/test_win32_ocr.py`**

Test assertions to pin:
1. **Unavailable / unsupported detector fails closed (AC-14):** `MISSING_LANGUAGE`, `NO_PACKAGE_IDENTITY`, `ACTIVATION_FAILED`, or `width > max_image_dimension` returns `ok=False`, `available=False`, `has_auth_or_password_screen=None`, `nodes=()` — never marks frame safe (`False`).
2. **Remaining deadline enforcement (AC-06, Review Focus #2):** `remaining_budget_ms <= 0` returns immediately without calling backend; backend sleeping longer than `remaining_budget_ms` returns `ok=False`, `timed_out=True`, `has_auth_or_password_screen=None`, `nodes=()` and discards late words.
3. **Protection-before-pruning (AC-06, Review Focus #1):** 115 raw words where word #108 is `"One-Time Password"` or `"2FA"` sets `has_auth_or_password_screen=True`, returns `nodes=()` (zero raw words leaked) even though word #108 exceeds `MAX_OCR_NODES = 100`.
4. **UIA IoU deduplication & `@1` vs `@17` preservation:** Words with `compute_rect_iou(word.rect, uia.rect) >= 0.5` are dropped while non-overlapping words receive canonical `@1..@100` refs in deterministic reading order; distinct `"File"` (`@1`) and `"Documentation"` (`@17`) retain exact refs; template delimiters in OCR text are stripped via `sanitize_untrusted_text`.
5. **Scope gate:** `scope_permitted=False` never calls `backend.recognize(...)`.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_win32_ocr -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `kaya/perception/win32_ocr.py`**

Implement `compute_rect_iou`, auth/password token screening over ALL raw OCR words before deduplication/cap, single-slot timeout wrapper (`threading.Thread` + `Event`) discarding late data, `OcrPipeline`, and lazy `WinRtOcrBackend` with guaranteed `SoftwareBitmap.close()` cleanup.

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add kaya/perception/win32_ocr.py tests/unit/test_win32_ocr.py
git commit -m "feat(slice2): add hardened WinRT OCR pipeline with protection-before-pruning and IoU dedup"
```

---

### Task 5: Read-Only `Win32GuideOperator`

**Files:**
- Create: `kaya/perception/operator_win32.py`
- Test: `tests/unit/test_operator_win32.py`

**Interfaces:**
- Consumes: `kaya.core.schemas` (`DeviceOperator`, `DeicticAnchor`, `EffectLevel`, `HudViewModel`, `ObservationBundle`, `RectPhys`), `kaya.core.coords.phys_to_vlm_norm`, `kaya.safety.ledger.AuthLedger`, `kaya.perception.win32_uia` (`UiaWorker`, `UiaScopeTarget`), `kaya.perception.win32_vision` (`VisionSessionManager`), `kaya.perception.win32_ocr` (`OcrPipeline`)
- Produces (from `kaya.perception.operator_win32`):
  - `ByteFlowCounters(frozen=True, slots=True)`: `acquired_bytes: int`, `inspected_bytes: int`, `sent_bytes: int`, `retained_bytes: int`, `written_bytes: int` (`written_bytes` always `0`)
  - `ForegroundWindowSnapshot(frozen=True, slots=True)`: `hwnd: int`, `pid: int`, `exe: str`, `title: str`, `source_id: str`, `dwm_bounds_phys: RectPhys`, `is_elevated: bool | None`, `is_secure_or_fullscreen_game: bool | None`, `is_browser: bool`, `cursor_phys: tuple[int, int]`, `selected_text: str | None = None`
  - `WindowInfoProvider(Protocol)`: `get_foreground(self) -> ForegroundWindowSnapshot | None`, `is_hud_excluded_verified(self) -> bool`, `now_qpc(self) -> int`, `now_ms(self) -> int`
  - `Win32GuideOperator` (implements `DeviceOperator` — strictly read-only, zero actuation methods):
    - `async def observe(self, *, grant_id: str, need_image: bool = False, force_ocr: bool = False) -> ObservationBundle`
    - `async def capture_deictic_anchor(self, *, grant_id: str) -> DeicticAnchor`
    - `def render_hud(self, view_model: HudViewModel) -> None`
    - `def verify_guide_target(self, *, obs_id: str, ref: str, source_id: str) -> bool`
    - `def release_frame_lease(self, lease_id: str) -> None`
    - `byte_counters -> ByteFlowCounters`
    - `close() -> None`

- [ ] **Step 1: Write the failing test in `tests/unit/test_operator_win32.py`**

Test assertions to pin:
1. **Strict Guide read-only isolation (AC-09, AC-04):** `Win32GuideOperator` satisfies `DeviceOperator` and exposes ZERO actuation attributes (`dispatch`, `click`, `send_input`, `invoke`, `type_text`, `cleanup_inputs` all absent).
2. **Scope-before-read (AC-06):** Missing/revoked/expired grant or out-of-scope `source_id` raises `PermissionError` before calling UIA, WGC, or OCR (`byte_counters.acquired_bytes == 0`, `written_bytes == 0`).
3. **Least-necessary path (`docs/06 §2`):** `observe(grant_id=..., need_image=False, force_ocr=False)` calls UIA only (zero WGC/OCR calls) when UIA succeeds and clears protection.
4. **Conditional WGC + OCR + deadline subtraction + skew check:** `observe(..., need_image=True, force_ocr=True)` verifies HUD exclusion, starts/acquires WGC frame lease, subtracts UIA elapsed time from OCR deadline (`220 ms`), merges deduplicated `@1..@100` OCR nodes, and rejects frame/UIA timestamp skew exceeding `max_skew_ms` -> revokes lease, returns `protection="UNKNOWN"`.
5. **Detector loss & HUD affinity failure (Review Focus #2, #4):** UIA timeout, unavailable/late OCR when `force_ocr=True`, or `is_hud_excluded_verified() == False` when `need_image=True` yields `protection="UNKNOWN"` (or `uia_timed_out=True`), `nodes=()`, `frame_lease_id=None`, and revokes any open lease.
6. **Deictic anchor safety (AC-06):** Requires active read grant; computes `cursor_norm_in_window` via `phys_to_vlm_norm`; strips `selected_text` to `None` when protection is not `PERMITTED` or when text contains auth/template content; never scrapes clipboard.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_operator_win32 -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `kaya/perception/operator_win32.py`**

Wire `AuthLedger.check_scope(..., effect_level=EffectLevel.PURE_READ)` before any read, orchestrate `UiaWorker` -> optional `VisionSessionManager` -> optional `OcrPipeline`, enforce `max_skew_ms`, track `ByteFlowCounters` (`written_bytes=0`), and forward `render_hud` to the configured `HudRenderer` callback. Keep module top-level stdlib-only (async methods use pure coroutines without importing `asyncio`).

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add kaya/perception/operator_win32.py tests/unit/test_operator_win32.py
git commit -m "feat(slice2): add read-only Win32GuideOperator with scoped perception and byte accounting"
```

---

### Task 6: Prompt Templates, 4-Segment Prompt Builder & Multimodal Budget Accounting

**Files:**
- Create: `spec/prompts/system1_act.txt`
- Create: `spec/prompts/system2_verify.txt`
- Create: `kaya/brain/prompt_builder.py`
- Test: `tests/unit/test_prompt_builder.py`

**Interfaces:**
- Consumes: `kaya.core.schemas` (`ExecutionMode`, `ObservationBundle`), `kaya.safety.sanitizer.sanitize_untrusted_text`
- Produces (from `kaya.brain.prompt_builder`):
  - Constants: `DEFAULT_SYSTEM1_PROMPT_PATH`, `DEFAULT_SYSTEM2_PROMPT_PATH`, `SYS1_RESPONSE_RESERVE = 96`, `SYS2_RESPONSE_RESERVE = 352`, `IMAGE_PATCH_STRIDE = 32`, `IMAGE_WRAPPER_OVERHEAD_TOKENS = 16`
  - `PromptBudgetExceededError(ValueError)`
  - `HistoryTurn(frozen=True, slots=True)`: `step_index: int`, `redacted_action: str`, `redacted_outcome: str`, `pinned: bool = False`
  - `PermissionView(frozen=True, slots=True)`: `grant_id: str`, `mode: ExecutionMode`, `allowed_sources: tuple[str, ...]`, `allowed_verbs: tuple[str, ...]`, `remaining_budget: int`, `unresolved_operation_ids: tuple[str, ...] = ()`, `revoked: bool = False`
  - `ImageAttachmentSpec(frozen=True, slots=True)`: `width: int`, `height: int`, `mime_type: str = "image/jpeg"`, `data_uri: str | None = None`
  - `PromptTokenBudget(frozen=True, slots=True)`: `context_limit: int`, `system_tokens: int`, `goal_tokens: int`, `history_tokens: int`, `permission_tokens: int`, `observation_tokens: int`, `image_tokens: int`, `response_reserve: int`, `total_tokens: int`, `dropped_history_turns: int`
  - `BuiltPrompt(frozen=True, slots=True)`: `messages: tuple[dict[str, object], ...]`, `budget: PromptTokenBudget`
  - `estimate_image_tokens(width: int, height: int, *, stride: int = 32, wrapper_overhead: int = 16) -> int`
  - `estimate_text_tokens(text: str) -> int`
  - `load_prompt_template(path: pathlib.Path) -> str`
  - `build_turn_prompt(*, system_prompt: str, user_goal: str, history: Sequence[HistoryTurn], permissions: PermissionView, observation: ObservationBundle, context_limit: int, images: Sequence[ImageAttachmentSpec] = (), system2_rubric: str | None = None, response_reserve: int = 96) -> BuiltPrompt`
  - `build_guide_chat_prompt(*, system_prompt: str, user_goal: str, conversation_turns: Sequence[tuple[str, str]], context_limit: int, response_reserve: int = 256) -> BuiltPrompt`

- [ ] **Step 1: Write the failing test in `tests/unit/test_prompt_builder.py`**

Test assertions to pin:
1. `spec/prompts/system1_act.txt` and `spec/prompts/system2_verify.txt` load cleanly, contain non-empty instructions, and have at most one DSL example per line.
2. **Multimodal accounting (`docs/08 §3`):** `estimate_image_tokens(384, 384, wrapper_overhead=0) == 144`, `estimate_image_tokens(1280, 720, wrapper_overhead=0) == 880` (nearest-even stride 32), `estimate_image_tokens(540, 1200, wrapper_overhead=0) == 646`, and rejects non-positive dimensions.
3. **Conservative text estimation (AC-17, Review Focus #5):** Does NOT use unsafe `len(utf8) // 2`; guarantees `estimate_text_tokens(text) >= len(text.encode("utf-8")) // 2 + 1` for non-empty multilingual/CJK/emoji strings and accounts for per-message template delimiters.
4. **4-segment ordering & untrusted delimiter isolation (T3):** Output messages preserve exact order: Segment 1 (fixed system prompt), Segment 2 (explicit user goal), Segment 3 (verified redacted history), Segment 4 (authoritative `PermissionView` + clearly delimited `<<<UNTRUSTED_OBSERVATION>>>` with chat-template tokens like `<|im_start|>system` stripped from node names and window title).
5. **Compaction preserves grants & unresolved ops (AC-17, Review Focus #5):** When tight `context_limit` requires dropping unpinned history turns, `dropped_history_turns > 0` while Segment 1, user goal, `PermissionView` (including `unresolved_operation_ids` and `revoked` flag), and current observation survive intact. When even with all unpinned history dropped `total_tokens > context_limit`, raises `PromptBudgetExceededError`.
6. **Guide conversational chat prompt (`docs/11 Subsystem 8`):** Explicitly marks zero execution authority and stays within `context_limit`.
7. **Boundary check:** `kaya/brain/prompt_builder.py` passes `tests/unit/test_boundaries.py`.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_prompt_builder -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Create `spec/prompts/system1_act.txt`, `spec/prompts/system2_verify.txt`, and implement `kaya/brain/prompt_builder.py`**

Keep `kaya/brain/prompt_builder.py` 100% stdlib-only (`dataclasses`, `pathlib`, `re`). Use exact integer nearest-even grid rounding (`round(dim / stride)` via integer half-to-even) for `estimate_image_tokens` plus wrapper overhead, and a conservative byte/word-aware upper-bound token estimator for text so overflows are refused before hitting the server.

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add spec/prompts/system1_act.txt spec/prompts/system2_verify.txt kaya/brain/prompt_builder.py tests/unit/test_prompt_builder.py
git commit -m "feat(slice2): add prompt templates and 4-segment budget-checked prompt builder"
```

---

### Task 7: Pure Inference Protocol Client, Power-Aware Server Manager & Split Conformal ZoomClick Gate

**Files:**
- Create: `kaya/brain/client.py`
- Create: `kaya/brain/server_manager.py`
- Create: `kaya/brain/conformal.py`
- Test: `tests/unit/test_brain_slice2.py`

**Interfaces:**
- Consumes: `kaya.config` (`BinaryManifest`, `KayaSettings`, `DEFAULT_LOOPBACK_HOST`), `kaya.core.admission` (`Decision`, `Profile`, `Sample`, `evaluate`), `kaya.core.schemas` (`EffectLevel`, `ExecutionMode`), `kaya.brain.prompt_builder.BuiltPrompt`
- Produces:
  - `kaya.brain.client`:
    - `InferenceProtocolError(ValueError)`, `InferenceSecurityError(PermissionError)`
    - `ServerProps(frozen=True, slots=True)`: `n_ctx: int`, `vision_enabled: bool`, `model_alias: str`
    - `TokenLogprob(frozen=True, slots=True)`: `token: str`, `logprob: float`, `top_logprobs: tuple[tuple[str, float], ...]`
    - `CompletionResult(frozen=True, slots=True)`: `content: str`, `finish_reason: str`, `token_logprobs: tuple[TokenLogprob, ...]`, `prompt_tokens: int`, `completion_tokens: int`, `cache_n: int`
    - `InferenceTransport(Protocol)`: `get_json(self, path: str, *, headers: Mapping[str, str], timeout_s: float) -> Mapping[str, object]`, `post_json(self, path: str, *, payload: Mapping[str, object], headers: Mapping[str, str], timeout_s: float) -> Mapping[str, object]`
    - `validate_loopback_endpoint(host: str, port: int, api_key: str) -> str`
    - `build_sys1_request(*, prompt: BuiltPrompt, grammar: str, max_tokens: int = 96, has_images: bool = False) -> dict[str, object]`
    - `build_sys2_request(*, prompt: BuiltPrompt, max_tokens: int = 352, reasoning_tokens: int = 256) -> dict[str, object]`
    - `build_chat_request(*, prompt: BuiltPrompt, max_tokens: int = 256) -> dict[str, object]`
    - `parse_server_props(raw: Mapping[str, object]) -> ServerProps`
    - `parse_chat_completion(raw: Mapping[str, object], *, allow_thinking: bool = False) -> CompletionResult`
    - `LlamaServerClient`: `fetch_props(self) -> ServerProps`, `complete_sys1(...) -> CompletionResult`, `complete_sys2(...) -> CompletionResult`, `complete_chat(...) -> CompletionResult`
  - `kaya.brain.server_manager`:
    - `ModelProfileKind(StrEnum)`: `AC_4B_CUDA`, `BATTERY_0_8B_CPU`, `UNAVAILABLE`
    - `PowerKind(StrEnum)`: `AC`, `BATTERY`, `UNKNOWN` (pure enum inside `brain/` so `brain/` never imports `platform_win32`)
    - `LaunchSpec(frozen=True, slots=True)`: `profile: ModelProfileKind`, `executable: pathlib.Path`, `args: tuple[str, ...]`, `port: int`, `api_key: str`, `n_ctx: int`, `vision_enabled: bool`, `memory_limit_bytes: int`
    - `ServerProcessLauncher(Protocol)`: `start(self, spec: LaunchSpec) -> int`, `stop(self, *, timeout_ms: int = 2000) -> bool`, `is_running(self) -> bool`
    - `build_llama_server_args(*, settings: KayaSettings, manifest: BinaryManifest, profile: ModelProfileKind, port: int, api_key: str, flash_attn: bool = True, cache_type_k: str = "q8_0", cache_type_v: str = "q8_0") -> LaunchSpec`
    - `ServerManager`: `select_profile(*, power: PowerKind, sample: Sample | None, now_ms: int) -> ModelProfileKind`, `ensure_profile(*, power: PowerKind, sample: Sample | None, now_ms: int, port: int) -> LaunchSpec | None`, `shutdown() -> bool`, `active_profile -> ModelProfileKind`, `state -> str`
  - `kaya.brain.conformal`:
    - `ConformalAction(StrEnum)`: `ACCEPT`, `ZOOM_REFINE`, `ABSTAIN_ASK`
    - `ConformalDecision(frozen=True, slots=True)`: `action: ConformalAction`, `calibrated_confidence: float`, `threshold: float`, `reason_code: str`
    - `TemperatureScaler`: `scale_logprobs(self, logprobs: Sequence[float]) -> float`
    - `SplitConformalZoomGate`: `fit(self, calibration_nonconformity_scores: Sequence[float], *, alpha: float = 0.1) -> float`, `decide(self, *, token_logprobs: Sequence[float], already_refined: bool, vision_enabled: bool, nearby_destructive_overlap: bool = False) -> ConformalDecision`

- [ ] **Step 1: Write the failing test in `tests/unit/test_brain_slice2.py`**

Test assertions to pin:
1. **Loopback security (AC-23, T8):** `validate_loopback_endpoint` accepts only `"127.0.0.1"`, valid port `1024..65535`, non-empty Bearer `api_key`; rejects `"0.0.0.0"`, `"localhost"`, IPv6, empty key, or CRLF in key.
2. **Sys1/Sys2 request & response contracts (`docs/11 §4.2`):**
   - `build_sys1_request` sets `stream=False`, `id_slot=0`, `cache_prompt=True`, `chat_template_kwargs={"enable_thinking": False}`, `grammar=...`, `logprobs=True`, `top_logprobs=5`, `post_sampling_probs=False`, `max_tokens=96`.
   - `build_sys2_request` enables thinking, omits `grammar`, caps `max_tokens=352`.
   - `LlamaServerClient.complete_sys1(..., has_images=True)` raises `InferenceProtocolError` when `/props` reports `vision_enabled=False` (CPU profile rejects images!).
   - `parse_chat_completion` rejects `finish_reason="length"` (truncation), empty content, leaked `<think>` when `allow_thinking=False`, and extracts selected-token logprobs.
3. **Server CLI & power-aware profile manager (AC-16, AC-21, Review Focus #5):**
   - `build_llama_server_args` omits `--no-mlock` (absent on `b13721`), uses `bin/cuda/llama-server.exe` + projector for `AC_4B_CUDA` (`-c 8192 -np 1 -fa on -ctk q8_0 -ctv q8_0`) and `bin/cpu/llama-server.exe` without projector for `BATTERY_0_8B_CPU` (`-c 4096 -np 1 -ngl 0`).
   - Rejects `-fa off` combined with quantized `-ctv q8_0` (`ValueError`).
   - `PowerKind.UNKNOWN` selects `BATTERY_0_8B_CPU` (never `AC_4B_CUDA`); missing/stale `Sample` blocks admission (`UNAVAILABLE`).
   - On downgrade (`AC -> BATTERY`), stops previous model BEFORE launching CPU model; respects cooldown hysteresis and enters terminal `UNAVAILABLE` if stop fails.
4. **Split Conformal ZoomClick gate (AC-34):** High confidence -> `ACCEPT`; uncertain + `vision_enabled=True` + `already_refined=False` -> `ZOOM_REFINE`; uncertain after 1 crop (`already_refined=True`) or `vision_enabled=False` or `nearby_destructive_overlap=True` -> `ABSTAIN_ASK` (never allows >1 crop, never grants click authority).
5. **Boundary check:** `tests/unit/test_boundaries.py` passes with zero violations across all new `kaya/brain/` modules!

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_brain_slice2 -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `kaya/brain/client.py`, `kaya/brain/server_manager.py`, and `kaya/brain/conformal.py`**

Keep all three modules 100% pure stdlib (`dataclasses`, `enum`, `math`, `pathlib`, `secrets`, `typing`) plus `kaya.config`, `kaya.core.admission`, `kaya.core.schemas`, `kaya.brain.prompt_builder`. Zero `httpx`, `subprocess`, `socket`, `asyncio`, or `platform_win32` imports.

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add kaya/brain/client.py kaya/brain/server_manager.py kaya/brain/conformal.py tests/unit/test_brain_slice2.py
git commit -m "feat(slice2): add pure inference client, power-aware server manager, and conformal ZoomClick gate"
```

---

### Task 8: Concrete Loopback HTTP & Supervised Server Runtime Adapter

**Files:**
- Create: `kaya/inference_adapter.py`
- Test: `tests/unit/test_inference_adapter.py`

**Interfaces:**
- Consumes: `kaya.brain.client` (`InferenceTransport`, `InferenceSecurityError`, `validate_loopback_endpoint`), `kaya.brain.server_manager` (`LaunchSpec`, `ServerProcessLauncher`), `kaya.config` (`BinaryManifest`, `verify_manifest_files`), `kaya.supervisor` (`BoundedChildSupervisor`, `ProcessBackend`)
- Produces (from `kaya.inference_adapter`):
  - `HttpxLoopbackTransport`: concrete `InferenceTransport` with strict `http://127.0.0.1:<port>`, `trust_env=False`, `follow_redirects=False`, session `Bearer` auth, Host/Origin check, bounded response size (`MAX_RESPONSE_BYTES = 2_097_152`), lazy `httpx` client construction so module imports cleanly under `python -B -S`.
  - `SupervisedLlamaLauncher`: concrete `ServerProcessLauncher` wrapping `BoundedChildSupervisor` + mandatory `verify_manifest_files(manifest, root_dir=...)` pre-launch check; refuses launch if manifest fails or `bin/cpu` contains CUDA DLLs; redacts `--api-key` from diagnostic logs.
  - `LookupPolicyError(PermissionError)` & `validate_public_lookup_url(url: str) -> str` (SSRF-hardened HTTPS-only public URL validator rejecting loopback, RFC1918/private/link-local IPs, credentials, non-HTTPS schemes, and non-standard ports for opt-in zero-authority read-only background lookup per `docs/11 §1.1 #5`).

- [ ] **Step 1: Write the failing test in `tests/unit/test_inference_adapter.py`**

Test assertions to pin:
1. `HttpxLoopbackTransport` rejects non-`127.0.0.1` hosts, relative paths without leading `/`, redirect responses (`301`/`302`), missing/wrong `Authorization` header, and oversized responses; verifies `trust_env=False` and `follow_redirects=False` options passed to underlying client factory.
2. `SupervisedLlamaLauncher` calls `verify_manifest_files` before spawning via `BoundedChildSupervisor`; fails closed on missing/mismatched artifact or CUDA DLL in `bin/cpu/` (`spawn` call count == 0); delegates cleanly to `supervisor.start(...)` and `supervisor.stop(...)` on valid manifest; exposes redacted launch summary without leaking `--api-key`.
3. `validate_public_lookup_url` accepts clean `https://example.org/docs` and rejects `http://`, `file://`, `https://127.0.0.1/`, `https://169.254.169.254/`, `https://10.0.0.1/`, `https://[::1]/`, `https://user:pass@example.org/`.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_inference_adapter -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `kaya/inference_adapter.py`**

Keep top-level imports stdlib + internal `kaya.*` only; import `httpx` lazily inside the default client factory so unit tests pass under `python -B -S` with an injected fake HTTP session and real `.venv` callers use `httpx.Client(trust_env=False, follow_redirects=False, ...)`.

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add kaya/inference_adapter.py tests/unit/test_inference_adapter.py
git commit -m "feat(slice2): add authenticated loopback inference transport and supervised llama launcher"
```

---

### Task 9: Passive Per-Monitor Guide Overlay & Ambient Trusted Control Pill

**Files:**
- Create: `kaya/ui/__init__.py`
- Create: `kaya/ui/overlay_canvas.py`
- Create: `kaya/ui/control_pill.py`
- Test: `tests/unit/test_ui_slice2.py`

**Interfaces:**
- Consumes: `kaya.core.schemas` (`ExecutionMode`, `HudViewModel`, `RectPhys`, `RuntimeState`), `kaya.core.coords` (`MonitorGeometry`, `MonitorOverlaySlice`, `split_rect_across_monitors`), `kaya.platform_win32` (`WDA_EXCLUDEFROMCAPTURE`, `decode_wm_nchittest_lparam`, `set_and_verify_display_affinity`), `kaya.safety.ledger` (`ApprovalRequest`, `ValidityKey`), `kaya.safety.sanitizer.validate_guide_label`
- Produces:
  - `kaya.ui.overlay_canvas`:
    - `OverlayStyle(frozen=True, slots=True)`: `border_px: int = 2`, `high_contrast: bool = False`, `reduced_motion: bool = False`
    - `OverlayRenderState(frozen=True, slots=True)`: `visible: bool`, `slices: tuple[MonitorOverlaySlice, ...]`, `label: str`, `target_ref: str | None`, `style: OverlayStyle`, `affinity_verified: bool`
    - `DisplayAffinityVerifier(Protocol)`: `verify_hwnd_excluded(self, hwnd: int) -> bool`
    - `OverlayController`: `apply_hud_view(self, view: HudViewModel, *, monitors: Sequence[MonitorGeometry]) -> OverlayRenderState`, `on_user_click(self) -> OverlayRenderState`, `verify_capture_exclusion(self, hwnds: Sequence[int]) -> bool`, `invalidate_on_display_change(self) -> OverlayRenderState`, `decode_hit_test(self, lparam: int) -> tuple[int, int]`, `state -> OverlayRenderState`
    - `OverlayCanvasWindow`: guarded PySide6 passive click-through per-monitor window (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW`, re-verifies `WDA_EXCLUDEFROMCAPTURE` on show/DPI/move/recreate).
  - `kaya.ui.control_pill`:
    - `PillVisibility(StrEnum)`: `HIDDEN_TRAY`, `MICRO_SLIVER`, `APPROVAL_CARD`
    - `ApprovalCardModel(frozen=True, slots=True)`: `request_id: str`, `action_digest: str`, `validity_key: ValidityKey`, `source: str`, `effect_summary: str`, `payload_preview: str`, `recipient: str`, `scope_summary: str`, `expires_at_ms: int`, `displayed_at_ms: int`, `anchor_rect_qt: tuple[float, float, float, float]`
    - `ApprovalDecisionEvent(frozen=True, slots=True)`: `request_id: str`, `action_digest: str`, `validity_key: ValidityKey`, `approved: bool`, `channel: str`, `decided_at_ms: int`, `evidence_seq: int`
    - `ControlPillController`: `apply_hud_view(self, view: HudViewModel, *, now_ms: int) -> PillVisibility`, `show_approval_card(self, request: ApprovalRequest, *, source: str, effect_summary: str, payload_preview: str, recipient: str, scope_summary: str, now_ms: int, monitor: MonitorGeometry) -> ApprovalCardModel`, `on_mouse_down(self, *, now_ms: int, inside_approve_btn: bool, inside_deny_btn: bool, is_guide_click: bool = False) -> None`, `on_mouse_up(self, *, now_ms: int, inside_approve_btn: bool, inside_deny_btn: bool, is_guide_click: bool = False) -> ApprovalDecisionEvent | None`, `on_keyboard_decision(self, *, now_ms: int, approved: bool, chord_seq: int) -> ApprovalDecisionEvent | None`, `on_focus_lost(self) -> None`, `on_stop_clicked(self) -> None`, `tick_auto_fade(self, *, now_ms: int) -> PillVisibility`, `verify_capture_exclusion(self, hwnd: int) -> bool`, `unread_tray_items -> tuple[str, ...]`
    - `ControlPillWindow` & `KayaTrayController`: guarded PySide6 bottom-right `WS_EX_NOACTIVATE` micro-sliver + stationary approval card + system tray icon.

- [ ] **Step 1: Write the failing test in `tests/unit/test_ui_slice2.py`**

Test assertions to pin:
1. **Ambient 0 px idle & mixed-DPI split (AC-15, Review Focus #3):**
   - `IDLE`, `HALTED`, and `SUSPENDED_GAME` produce `OverlayRenderState.visible == False` (`slices == ()`, `0 px`).
   - `GUIDE_WAIT_CLICK` with `highlight_rect_phys=RectPhys(-100, 100, 200, 240)` spanning secondary monitor `[-1920, 0) @ 100%` and primary `[0, 1920) @ 125%` produces 2 exact `MonitorOverlaySlice`s with `qt_w`/`qt_h` matching exact physical-to-logical DPR math (`100.0` on left, `160.0` on right) and `style.border_px == 2`.
   - `on_user_click()` immediately retires the highlight (`visible == False`, `slices == ()`).
   - `decode_hit_test` handles negative secondary coordinates (`-100, -25`).
2. **Display-affinity verification & DPI invalidation (Review Focus #4):** Failed `DisplayAffinityVerifier` returns `False` and marks `affinity_verified=False`; `invalidate_on_display_change()` hides overlay and forces re-verification.
3. **Ambient tray-first ControlPill & auto-fade (`docs/11 Subsystem 7`):** Starts `HIDDEN_TRAY` (`0 px`); transitions to `MICRO_SLIVER` on active message; auto-fades back to `HIDDEN_TRAY` after fade interval and records unread result in `unread_tray_items`; stays `HIDDEN_TRAY` on `SUSPENDED_GAME`.
4. **Stationary Approval Card & AC-05/T5 interaction binding (Review Focus #4):**
   - Card geometry stays anchored at bottom-right (`420x160`), never moved under cursor; requires `on_mouse_down` AFTER `displayed_at_ms` followed by `on_mouse_up` inside the same button before `expires_at_ms`.
   - Rejects: press held from before card replacement, release outside button, `is_guide_click=True` (Guide click NEVER approves!), expired request, focus loss between down and up, duplicate/replayed `on_mouse_up` or keyboard event, and STOP preemption.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_ui_slice2 -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `kaya/ui/__init__.py`, `kaya/ui/overlay_canvas.py`, and `kaya/ui/control_pill.py`**

Keep all pure controllers (`OverlayController`, `ControlPillController`) stdlib-only at module top; guard `PySide6` widget subclasses behind lazy imports so `python -B -S -m unittest` runs cleanly without `site-packages`.

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add kaya/ui/__init__.py kaya/ui/overlay_canvas.py kaya/ui/control_pill.py tests/unit/test_ui_slice2.py
git commit -m "feat(slice2): add passive mixed-DPI Guide overlay and ambient tray-first control pill"
```

---

### Task 10: Standalone `-S` WatchdogProc Runner & Session Handshake

**Files:**
- Modify: `kaya/watchdog/win32_watchdog.py`
- Test: `tests/unit/test_watchdog_runner.py`

**Interfaces:**
- Consumes: `kaya.watchdog.shm` (`SHM_TOTAL_SIZE`, `SESSION_ID_SIZE`, `Win32Event`, `Win32SharedMemory`, `read_core_line`, `write_watchdog_line`), `kaya.watchdog.win32_watchdog` (`WatchdogConfig`, `WatchdogController`, `OwnedInputJournal`, `Win32SignalSink`, `build_keyboard_device`, `build_mouse_device`, `build_remove_mouse_device`)
- Produces (from `kaya.watchdog.win32_watchdog`):
  - `WatchdogLaunchArgs(frozen=True, slots=True)`: `shm_name: str`, `halt_event_name: str`, `ptt_event_name: str`, `parent_pid: int`, `session_id: bytes`
  - `parse_watchdog_argv(argv: Sequence[str]) -> WatchdogLaunchArgs`
  - `build_watchdog_popen_args(script_path: pathlib.Path, *, shm_name: str, halt_event_name: str, ptt_event_name: str, parent_pid: int, session_id_hex: str) -> tuple[str, ...]`
  - `run_watchdog_main(argv: Sequence[str]) -> int` (and `if __name__ == "__main__": raise SystemExit(run_watchdog_main(sys.argv[1:]))`) — stdlib-only `-S` entrypoint validating parent PID & session ID, opening named SHM/events, creating hidden message-only window (`HWND_MESSAGE`), registering keyboard Raw Input & `Ctrl+Alt+Backspace` / `Ctrl+Shift+Space` hotkeys (failing closed if any registration fails), monitoring parent process handle & heartbeat lease, and unregistering mouse with `RIDEV_REMOVE` (`hwndTarget=NULL`) on exit.

- [ ] **Step 1: Write the failing test in `tests/unit/test_watchdog_runner.py`**

Test assertions to pin:
1. `parse_watchdog_argv` validates exact 5 arguments (`shm_name`, `halt_event_name`, `ptt_event_name`, positive `parent_pid`, 32-hex `session_id` non-all-zero) and rejects empty names, non-positive PID, wrong-length/zero session ID, or extra args.
2. `build_watchdog_popen_args` emits `[sys.executable, "-S", str(abs_script_path), ...]` with `-S` before script path and rejects relative or non-`.py` script paths.
3. Importing and invoking `python -B -S kaya/watchdog/win32_watchdog.py --help` exits cleanly with zero third-party imports.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_watchdog_runner -v`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Implement `WatchdogLaunchArgs`, `parse_watchdog_argv`, `build_watchdog_popen_args`, and `run_watchdog_main` in `kaya/watchdog/win32_watchdog.py`**

Keep 100% stdlib-only; validate all Win32 return codes (`CreateWindowExW`, `RegisterHotKey`, `RegisterRawInputDevices`, `OpenProcess`); clean up with `RIDEV_REMOVE` (`hwndTarget=None`) and close handles in `finally`.

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add kaya/watchdog/win32_watchdog.py tests/unit/test_watchdog_runner.py
git commit -m "feat(slice2): add standalone -S WatchdogProc runner and launch contract"
```

---

### Task 11: Consenting Guide Fixture App & Opt-In Live Acceptance Harness

**Files:**
- Create: `kaya/ui/guide_fixture.py`
- Create: `tests/replay/live_slice2_guide_check.py`
- Test: `tests/unit/test_guide_fixture.py`

**Interfaces:**
- Consumes: `kaya.core.schemas` (`RectPhys`, `ExecutionMode`), `kaya.platform_win32` (`WDA_EXCLUDEFROMCAPTURE`, `WDA_NONE`, `enable_per_monitor_dpi_v2`, `query_window_dwm_bounds`, `set_and_verify_display_affinity`), `kaya.perception.{win32_uia,win32_vision,win32_ocr,operator_win32}`, `kaya.ui.{overlay_canvas,control_pill}`
- Produces:
  - `kaya.ui.guide_fixture`:
    - `FixtureControlSpec(frozen=True, slots=True)`: `control_id: str`, `role: str`, `label: str`, `automation_id: str`, `rel_rect: tuple[int, int, int, int]`
    - `ConsentingFixtureModel`: pure state model for the consenting Settings Toggle fixture (`toggle_dark_mode`, `scale_slider`, `file_button`, `docs_button`, `popup_trigger`, same-process modal dialog state, positive-control marker color `#FF00FF` for `WDA_EXCLUDEFROMCAPTURE` testing) — stdlib-only at module top so testable under `-S`.
    - `ConsentingGuideFixtureWindow`: guarded PySide6 consenting window exposing real accessible controls, same-process modal dialog, and positive-control marker toggle.
  - `tests/replay/live_slice2_guide_check.py`: **opt-in** CLI script (NEVER auto-collected by `unittest` or `pytest`, filename does not start with `test_`) that launches the consenting fixture on Windows, runs DPI-v2 + UIA + WGC + `WDA_EXCLUDEFROMCAPTURE` positive/negative control + same-process popup + 0-injected-input check, and writes a redacted JSON evidence summary to stdout (separating live evidence from offline replay per `docs/07 AC-35`).

- [ ] **Step 1: Write the failing test in `tests/unit/test_guide_fixture.py`**

Test assertions to pin:
1. `ConsentingFixtureModel` exposes deterministic ground-truth controls (`toggle_dark_mode`, `file_button`, `docs_button`), toggles dark mode only on explicit user action, opens/closes same-process modal popup cleanly, and tracks `injected_event_count == 0`.
2. `ConsentingFixtureModel.to_raw_uia_snapshot(...)` generates a valid `RawUiaSnapshot` for offline replay with exact physical bounding rects offset by window origin.
3. Importing `kaya.ui.guide_fixture` succeeds under `python -B -S` without importing `PySide6`.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -B -S -m unittest tests.unit.test_guide_fixture -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `kaya/ui/guide_fixture.py` and `tests/replay/live_slice2_guide_check.py`**

Ensure `tests/replay/live_slice2_guide_check.py` is strictly opt-in (only executes when invoked directly as a script) and adheres to `docs/13` evidence reporting (build/git hash, interpreter, fixture ID, measured timings, `0` injected events, simulated vs live tag).

- [ ] **Step 4: Run tests and static checks**

Run: `python -B -S -m unittest discover -s tests/unit -v; .venv\Scripts\ruff.exe check kaya tests; .venv\Scripts\mypy.exe kaya tests`
Expected: All tests PASS, ruff and mypy clean.

- [ ] **Step 5: Commit**

```powershell
git add kaya/ui/guide_fixture.py tests/replay/live_slice2_guide_check.py tests/unit/test_guide_fixture.py
git commit -m "feat(slice2): add consenting Guide fixture and opt-in live Windows verification harness"
```

---

### Task 12: DPI-v2 Entrypoint & Slice 2 End-to-End Acceptance Suite

**Files:**
- Create: `kaya/__main__.py`
- Create: `tests/replay/test_slice2_guide_e2e.py`
- Test: `tests/unit/test_main_entry.py`

**Interfaces:**
- Consumes: `kaya.platform_win32.enable_per_monitor_dpi_v2`, `kaya.config` (`load_binary_manifest`, `verify_manifest_files`), `kaya.core.orchestrator.TurnOrchestrator`, `kaya.runtime_adapters`, `kaya.perception.operator_win32.Win32GuideOperator`, `kaya.brain.{gbnf,dsl_parser,prompt_builder,client,server_manager,conformal}`, `kaya.ui.{overlay_canvas,control_pill}`, `kaya.memory.flight_recorder.FlightRecorder`
- Produces:
  - `kaya/__main__.py`: Line-1 `enable_per_monitor_dpi_v2()` initialization (executed in `main()` before any Qt/perception import), CLI flags `--check-manifest`, `--guide-fixture`, `--version`, returning exit code `0`/`1`/`2`; strictly read-only `ExecutionMode.GUIDE` (`actuator=None`) in Slice 2.
  - `tests/replay/test_slice2_guide_e2e.py`: Full Slice 2 end-to-end integration test suite wiring ALL real Slice 1 + Slice 2 components together with a deterministic consenting Settings Toggle fixture and zero live OS side effects.

- [ ] **Step 1: Write the failing tests in `tests/unit/test_main_entry.py` and `tests/replay/test_slice2_guide_e2e.py`**

`tests/unit/test_main_entry.py`:
- Verifies `kaya/__main__.py` initializes per-monitor DPI v2 before any GUI/Qt import (checked via AST / call-order test).
- Verifies `--version` returns `0` cleanly under `python -B -S`.
- Verifies `--check-manifest` on a missing root fails closed with non-zero exit code.

`tests/replay/test_slice2_guide_e2e.py` (pins EVERY Slice 2 exit criterion from `docs/11 §6`):
1. **Consenting Settings Toggle fixture & exact target IDs:** Guide observes consenting fixture (`#1` Dark Mode toggle, `#2` Scale slider, OCR `@1` File vs `@17` Documentation), builds 4-segment prompt + dynamic Guide GBNF, parses `mark #1 Dark Mode` and `mark @1 File` (rejecting `@17` swap and pipe-injected labels), renders 2 px outline, retires immediately on user click, and records `0` injected events.
2. **Mixed-DPI verified highlights (`125%` primary + `-1920..0 @ 100%` secondary):** Highlight spanning or placed on both monitors produces exact logical Qt rectangles with `0 px` alignment error; negative `WM_NCHITTEST` coords decode accurately.
3. **Same-process popup replacement:** Modal dialog in the same PID replaces `#1` -> `verify_guide_target` fails, stale mark retires immediately, fresh observation required, `0` dispatches.
4. **Detector loss:** UIA 250 ms timeout, OCR unavailable / missing language / late arrival past remaining budget, and WGC display-affinity verification failure all fail closed (`protection="UNKNOWN"` / `uia_timed_out=True`), discard late data, revoke frame leases, and leak zero unscreened text.
5. **Scoped capture & AC-06 canary isolation:** Synthetic canary secrets in (a) ungranted window, (b) elevated window, (c) fullscreen game, (d) UIA password node #85, (e) OCR OTP word #105, and (f) scheme-less browser Omnibox `login.example/2fa` produce zero acquired/leaked bytes in prompts, HUD views, and `FlightRecorder.export_redacted()`, with `byte_counters.written_bytes == 0`.
6. **Zero injected events including cleanup on STOP / peer loss / crash:** Triggering `Ctrl+Alt+Backspace` STOP, watchdog heartbeat loss, and orchestrator crash during Guide mode halts cleanly, retires overlay, and issues `0` cleanup/input actions.
7. **Loopback inference + power profile + Split Conformal ZoomClick + Guide Chat:** Authenticated `127.0.0.1` loopback transport rejects wrong host/token; `UNKNOWN` power selects CPU `0.8B` (which rejects image prompts); uncertain Sys1 logprobs trigger at most 1 `zoom` crop (`384x384`) before abstaining (`ask`); multi-turn conversational Guide chat (`say`/`ask`) works with zero execution authority.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -S -m unittest tests.unit.test_main_entry -v; .venv\Scripts\pytest.exe tests/replay/test_slice2_guide_e2e.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `kaya/__main__.py` and `tests/replay/test_slice2_guide_e2e.py`**

Implement `kaya/__main__.py` with strict DPI-v2-first startup and read-only Guide CLI, and implement the full Slice 2 E2E replay suite using only public KAYA APIs.

- [ ] **Step 4: Run full verification suite**

Run:
```powershell
python -B -S -m unittest discover -s tests/unit -v
.venv\Scripts\pytest.exe tests/replay -v
.venv\Scripts\ruff.exe check kaya tests
.venv\Scripts\mypy.exe kaya tests
```
Expected: All unit tests (including `test_boundaries.py`), all Slice 1 + Slice 2 replay tests, `ruff`, and `mypy --strict` pass with 0 errors and 0 warnings.

- [ ] **Step 5: Commit**

```powershell
git add kaya/__main__.py tests/unit/test_main_entry.py tests/replay/test_slice2_guide_e2e.py
git commit -m "feat(slice2): add DPI-v2 entrypoint and complete read-only Windows Guide E2E suite"
```
