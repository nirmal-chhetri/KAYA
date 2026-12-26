# 11 — KAYA system and subsystem design

**Last updated:** December 26, 2026
**Status · Slice 0 in progress.** [Component probes](./12-slice0-hardware-feasibility-results.md) and [offline tests](./13-engineering-and-verification.md) cover separate questions. Integrated hardware, safety and release gates remain open.
**Companion Docs:** [05-safety-and-security.md](./05-safety-and-security.md) · [06-architecture-blueprint.md](./06-architecture-blueprint.md) · [08-bottleneck-solutions.md](./08-bottleneck-solutions.md) · [10-methodology-intuitive-scientific-engineering.md](./10-methodology-intuitive-scientific-engineering.md)

This document defines the proposed runtime and delivery order. [05](./05-safety-and-security.md) defines safety rules and T1–T12. [10](./10-methodology-intuitive-scientific-engineering.md) defines how to measure outcomes. Earlier research supplies hypotheses. In a conflict, suspend the affected capability until the contracts and tests agree. [07](./07-blind-spots-and-mitigations.md) maps the review findings to regression cases.

---

## 1. System Intent, Hard Constraints & Anti-Goals

### 1.1 Product scope

Build a local Windows 11 assistant with a separate Android 14–16 feasibility track. No cloud service is required. Start with text and a read-only Guide in a consenting test application. Evaluate four workflows against manual baselines.

1. **Guide** highlights a verified control and waits for the person to act. A wrong highlight counts as an error.
2. **Smart Assist** proposes one reversible effect on a known target. Add push-to-talk (PTT) after interruption tests.
3. **Scoped Auto** performs explicitly granted file operations with a preview, per-item receipts and recovery. PDF ingestion requires its own parser and scope.
4. **Personal macros** reuse approved templates with fresh guards at every step. Measure completed tasks including fallback time.
5. **Conversational chat & read-only background lookup** answers multi-turn questions and runs opt-in read-only web lookups (via `httpx`, zero OS input, zero window focus steal, no CAPTCHA/anti-bot bypass) so fullscreen video and foreground work stay uninterrupted. Chat and background lookups carry zero execution authority.

### 1.2 Reported host baseline and unverified targets

The December 25 baseline and [December 26 component probes](./12-slice0-hardware-feasibility-results.md) are separate samples. Use [03](./03-hardware-and-models.md) for profile selection and live resource admission. No historical free-memory value is a launch threshold.
* **GPU.** RTX 4050 Laptop, 6,141 MiB total, driver 610.91. Earlier readings showed 5,550–5,755 MiB free and P8 at 1.98 W. On December 26 the reported idle range was 5,750–5,854 MiB free. The 4B probe reported 3,873 MiB VRAM and 1,877 MiB free. The CPU probe reported P8 at 1.84 W with no VRAM change. GPU power-off remains unverified.
* **CPU / iGPU** — AMD Ryzen 7 7840HS (8C/16T, AVX-512) and Radeon 780M. Compare a CPU-only battery profile against idle power with KAYA disabled.
* **Memory** — 15.29 GB reported, about 2.5 GB free in the earlier sample and 2.22 GB on December 26. Target ≤450 MB (450,000,000 bytes) simultaneous summed working sets of WatchdogProc and CoreHostProc including HUD and speech. Include any additional non-model helper processes in the same cap. Separately report shared pages, private commit, server host memory, total system pressure and GPU residency. Target zero attributable WDDM fallback. Treat <900 MB as a separate proposed CPU server target. Count the server when deciding if the laptop can run the workload.
* **Display:** `1920×1080` physical @ **`125%` DPI scaling** (`1536×864` logical; `DWMWA_EXTENDED_FRAME_BOUNDS` verified at `1920×1020` maximized above `60 px` taskbar).
* **Windows installation.** The probe host had no local C or Rust compiler. Require prebuilt Windows x64 wheels for CPython 3.12.15 and verified prebuilt llama.cpp archives with isolated CPU and CUDA directories. The probe imported 16/16 modules with no source builds but installed conflicting OpenCV packages. Require a clean repeat of section 5.2. Git is development tooling.
* **Acceptance targets** — use paired runs, sample sizes and uncertainty from chapter 10.
  * Hardware interruption from qualifying input to blocked dispatch, queue invalidation and owned-input cleanup — P99 <15 ms nominal and <20 ms under stress. Report each channel and the latency from first contact separately. A missed event is a failure.
  * Optional hands-free stop — P95 ≤180 ms from labeled end of keyword to blocked dispatch. Record from onset too, plus false pauses and missed commands.
  * Perception from observation request through approved result, including queueing, preparation and any resize — ≤40 ms for UIA alone and ≤175 ms with 1080p OCR. Record misses and timeouts. Both paths exceeded target in the reported browser or dense-text examples.
  * AC Qwen3.5-4B System 1 step — P50 ≤900 ms and P95 ≤1,800 ms. Use [10](./10-methodology-intuitive-scientific-engineering.md) for start and end events. Warm image prefill alone took 675.2 ms. No complete-step distribution is available.
  * Default persistence — zero application-written plaintext capture artifacts, including temporary files and crash logs. Assess OS paging, hibernation and dumps separately.

### 1.3 Explicit Anti-Goals
* **Silent Kill-Switch Death:** Any design using Python `WH_KEYBOARD_LL` (which Windows silently unhooks on `LowLevelHooksTimeout`) or ignoring laptop Precision Touchpad movement (`hDevice == NULL`).
* **UI Deadlocks:** Any COM STA/UIA call on the Qt UI thread or un-clamped `20,000 ms` `TransactionTimeout` hanging perception on a frozen tab.
* **Passive Babysitting UX:** Making the user watch 15 slow mouse clicks over 30 seconds instead of using native UIA primitives, Guide mode or individually verified steps.
* **Recall-Style Forensic Honeypot:** Writing plaintext screenshots into `%LOCALAPPDATA%` where user-mode infostealers can harvest them.
* **Platform conflicts.** Do not require security exclusions or bypass OS controls. Suspend on protected surfaces and test deployment with the intended endpoint protections.

---

## 2. Top-Level Architectural Approaches Compared

| Candidate | Expected advantage | What must be checked |
|---|---|---|
| One Python host plus model server | Fewer process boundaries | UI, COM or interpreter failure can disable stop handling |
| Worker per subsystem | Isolates blocked work | Measure interpreter duplication, transfer cost and ownership complexity |
| Independent watchdog, CoreHost and model server | Keeps stop detection outside Python UI and model workloads | Verify liveness, cleanup, CPU contention and actual total memory |

Start with three processes. Capture still copies data into owned buffers. If a native UIA call cannot be bounded, evaluate a replaceable worker process. Compare cost and fault recovery before changing the baseline. Use the [failure matrix](./06-architecture-blueprint.md). Keep authoritative state outside replaceable workers. Test native crashes separately from provider timeouts. Additional process boundaries require measured memory, response and recovery evidence.

---

## 3. Process ownership and interprocess communication

```mermaid
flowchart TB
    subgraph P1["WatchdogProc · Python 3.12 isolated script"]
        RAW["Keyboard and mode-scoped mouse Raw Input, PTT and STOP"]
        DRIFT["Cursor observations, event-loop heartbeat and parent exit"]
        KEYUP["Release confirmed agent-owned input once"]
    end

    subgraph IPC1["Session-scoped IPC with acknowledged events"]
        SHM["128-Byte Named Shared Memory: Line 0 CoreWriter | Line 1 WatchdogWriter"]
        EVT["Win32 Manual-Reset HaltEvent + Auto-Reset PttEvent"]
    end

    subgraph P2["CoreHostProc · per-monitor DPI v2"]
        T0["Qt main thread · passive overlay and interactive controls"]
        T1["T1 Asyncio Orchestrator Thread: Statechart + Escrow + PolicyShield + Executor + FlightRecorder"]
        T2["T2 COM MTA Thread: IUIAutomation2 (250/400ms Timeouts) + Thread-Local (obs_id, Element*) Cache"]
        T3["T3 Vision Thread: Scoped WGC on demand or warm trial, optional JPEG and OCR"]
        T4["T4 Audio · PTT command and optional keyword listener"]
    end

    subgraph P3["Process 3 · one isolated llama-server backend in an owned Job Object"]
        LLM["AC 4B CUDA with projector or unverified 2B alternative · battery 0.8B CPU text"]
    end

    RAW --> SHM
    DRIFT --> SHM
    RAW -->|"Escx2 / Halt Hotkey / PTT"| EVT
    DRIFT -->|"Override or loss of peer"| EVT
    EVT -->|"Halt with confirmed ownership"| KEYUP
    T1 <--> SHM
    T3 -->|"FrameSnapshot (D3D11 unmapped)"| T1
    T2 <-->|"Bounded Queue (250ms CB)"| T1
    T4 -->|"Live Captions / Standalone Stop / Final Text"| T1
    T1 <-->|"Qt Queued Signals (Async)"| T0
    T1 <-->|"HTTP/1.1 JSON + Dynamic GBNF"| LLM
```

### 3.1 WatchdogShm layout and publication

The offline layout check confirmed the original 19 offsets and 128 bytes on x64. Retain those offsets and reuse padding as shown below. Version this revision in a session handshake. Require matching layout version, size, session ID and verified peer handles before arming. Restrict access to this session. A single writer alone cannot publish a coherent multi-field snapshot.

Use a **writer-wait-free seqlock** per cache line (versioned in the session handshake: an atomic `uint32` sequence counter incremented to odd before writing and to even after a release fence). The writer (`WatchdogProc` on line 1, `T1` on line 0) **never blocks** on a cross-process mutex or peer lock; readers copy the line inside a bounded retry loop (`<= 16` retries) and close admission on a stalled/torn read, stale heartbeat, or invalid session. The emergency stop `HaltEvent` remains completely lock-free and independent. Treat events as wakeups, counters as progress, and a separate bounded acknowledged channel as the source of approval requests, input ownership, and click records. Never infer a missing event from the latest coordinates.

#### Cache Line 0 (`Offsets 0..63` — Written **ONLY** by `CoreHostProc` `T1`, Read by `WatchdogProc`)
| Offset | Field | C Type | Semantics |
| :-: | :--- | :---: | :--- |
| `0` | `magic` | `uint32` | `0x41435348`, bytes `HSCA` in little-endian memory. |
| `4` | `armed_state` | `uint32` | 0 disarmed, 1 executing, 2 awaiting a person, 3 suspended, 4 Guide. Only 1 admits an authorized OS effect. |
| `8` | `core_epoch` | `uint64` | Single-writer monotonic counter incremented (`+= 1`) by `T1` on new task, PTT barge-in, or voice stop. |
| `16` | `inject_active_until_qpc` | `int64` | Expected movement deadline for diagnostics. Never suppress STOP or unknown physical input. |
| `24` | `expected_cursor_xy` | `uint64` | Low 32 bits x, high 32 bits y. Decode both as signed coordinates. |
| `32` | `esc_allow_until_qpc` | `int64` | Reserved, zero. No timed exception for escape. |
| `40` | `core_heartbeat_qpc` | `int64` | Advance on orchestrator progress, initially every 100 ms. Test a 300 ms lease under load, independently of the hardware stop target. |
| `48` | `active_modifiers_mask` | `uint32` | Diagnostic summary only. Per-side key and button ownership lives in the input journal. |
| `52` | `core_seq` | `uint32` | Seqlock counter for line 0 (even = stable, odd = write in progress); reuses former padding at offset 52 without shifting any offsets. |
| `56` | `halt_ack_epoch` | `uint64` | Latest watchdog stop handled by T1. |

#### Cache Line 1 (`Offsets 64..127` — Written **ONLY** by `WatchdogProc`, Read by `CoreHostProc`)
| Offset | Field | C Type | Semantics |
| :-: | :--- | :---: | :--- |
| `64` | `watchdog_epoch` | `uint64` | Single-writer monotonic counter incremented (`+= 1`) by `WatchdogProc` on every hardware halt. |
| `72` | `halt_reason` | `uint32` | `0=NONE`, `1=ESC_DOUBLE`, `2=MOUSE_OVERRIDE`, `3=HOTKEY`, `4=HEARTBEAT_LOST`. |
| `76` | `ptt_held` | `uint32` | `1` while `Ctrl+Shift+Space` is physically held down, `0` upon release. |
| `80` | `ptt_press_seq` | `uint64` | Incremented on every `WM_HOTKEY` (`ID_PTT`) press; triggers `PttEvent`. |
| `88` | `last_hw_left_down_qpc` | `int64` | `QPC` timestamp stamped when `WM_INPUT` observes `RI_MOUSE_LEFT_BUTTON_DOWN` during `armed_state == 2`. |
| `96` | `hw_approve_seq` | `uint64` | Incremented on dynamically registered `Ctrl+Alt+Y` approve hotkey while `armed_state == 2` (backed by physical `WM_INPUT` `VK_Y` make code). |
| `104` | `last_guide_click_xy` | `uint64` | Last sampled Guide point, for diagnostics. |
| `112` | `guide_click_seq` | `uint64` | Increment on each Guide button event. A gap invalidates the label. |
| `120` | `watchdog_heartbeat_qpc` | `int64` | Advances only on progress of the input pump. Same lease as the core. |

*Line 1 seqlock:* Place `watchdog_seq` (`uint32`) in the versioned handshake extension (immediately following byte 127) so offsets `0..127` remain unchanged.

**Validity key.** Tag every request, observation, approval and callback with session, task, `EpochPair = (watchdog_epoch, core_epoch)`, `turn_gen` and, where relevant, `obs_id`. T1 advances the core epoch on task replacement, cancellation or revocation and advances the generation before each new observation or invalidation. Never reuse counters after restart. Drop mismatches before publication and again on the dispatch thread. Late receipts can resolve old operations but cannot authorize new work. Add worker identity and generation to requests and replies at every replaceable boundary. Never accept a late reply as a fresh decision. Independent recovery evidence must name the original operation.

---

## 4. Deep-Dive Design of All 10 Subsystems

### Subsystem 1 — `spec/`, `DeviceOperator` Protocol & Canonical Schemas (`kaya/core/schemas.py`)

```python
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from collections.abc import Mapping
from types import MappingProxyType
from typing import Protocol

PROVENANCE_MAGIC: int = 0x0A070C72  # Valid 32-bit hex fitting Win32 ULONG & ULONG_PTR
MAX_UIA_NODES: int = 80
MAX_OCR_NODES: int = 100

class ExecutionMode(StrEnum):
    GUIDE = "GUIDE"               # Visual highlights only (0 OS inputs)
    SMART_ASSIST = "SMART_ASSIST" # Explicitly enabled after controlled tests
    SCOPED_AUTO = "SCOPED_AUTO"   # Auto inside pinned apps/paths, confirm external/comms

class EffectLevel(IntEnum):
    PURE_READ = 0                 # Display, ask, wait. Reads still need scope.
    LOCAL_EPHEMERAL = 1           # Proven transient behavior only
    IN_APP_REVERSIBLE = 2         # Verified target, reversible effect
    FS_REVERSIBLE = 3             # Scoped with tested recovery
    EXTERNAL_IRREVERSIBLE = 4     # Known commit. Unknown effects require handoff.

class RuntimeState(StrEnum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    OBSERVING = "OBSERVING"
    FAST_JIT = "FAST_JIT"
    SYS1_INFER = "SYS1_INFER"
    POLICY_CHECK = "POLICY_CHECK"
    GUIDE_WAIT_CLICK = "GUIDE_WAIT_CLICK"
    AWAIT_HUMAN = "AWAIT_HUMAN"
    EXECUTING = "EXECUTING"
    SETTLE_VERIFY = "SETTLE_VERIFY"
    SYS2_RECOVER = "SYS2_RECOVER"
    HALTED = "HALTED"
    SUSPENDED_GAME = "SUSPENDED_GAME"
    RECONCILING = "RECONCILING"

@dataclass(frozen=True, slots=True)
class RectPhys:
    left: int
    top: int
    right: int
    bottom: int
    @property
    def center(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)
    @property
    def width(self) -> int: return max(0, self.right - self.left)
    @property
    def height(self) -> int: return max(0, self.bottom - self.top)

@dataclass(frozen=True, slots=True)
class AffordanceNode:
    ref: str                      # "#1".."#80" (UIA) or "@1".."@100" (OCR)
    source: str                   # "uia" | "ocr"
    role: str                     # "Button", "Edit", "ToolTip", "Text", etc.
    name: str                     # Sanitized visible text
    automation_id: str            # UIA AutomationId or Android viewIdResourceName
    help_text: str                # UIA HelpText (30013) or Android tooltipText
    rect_phys: RectPhys           # Physical virtual-desktop pixels
    is_enabled: bool | None = None
    is_password: bool | None = None
    is_scrollable: bool = False
    supports_invoke: bool = False
    supports_set_value: bool = False

@dataclass(frozen=True, slots=True)
class DeicticAnchor:
    cursor_phys: tuple[int, int]
    cursor_norm_in_window: tuple[int, int] | None  # [0..1000] inside capture_rect_phys
    hovered_node_ref: str | None
    hovered_node_name: str | None
    selected_text: str | None     # Only after source and content clearance
    fg_hwnd: int
    fg_exe: str
    fg_title: str
    fg_verified_origin: str | None = None  # Validated complete URL/origin only; never inferred from scheme-less text
    fg_display_address: str | None = None  # Untrusted Omnibox text; restriction/denylist screening only

@dataclass(frozen=True, slots=True)
class ObservationBundle:
    obs_id: str
    session_id: str
    task_id: str
    source_id: str                # Process lifetime, window, document and display
    protection: str               # PERMITTED, RESTRICTED or UNKNOWN
    epoch_pair: tuple[int, int]
    turn_gen: int
    captured_qpc: int
    capture_rect_phys: RectPhys   # Verified visible content and origin
    fg_hwnd: int
    fg_pid: int
    fg_exe: str
    fg_title: str
    fg_verified_origin: str | None         # Validated complete URL/origin only; None for scheme-less text or uncertain identity
    fg_display_address: str | None         # Untrusted Omnibox text (e.g. scheme-less Chrome/Brave host/path); restriction-only, never grants trust or open()
    is_elevated: bool | None
    focused_is_password: bool | None
    has_auth_or_password_screen: bool | None
    is_secure_or_fullscreen_game: bool | None
    uia_timed_out: bool
    nodes: tuple[AffordanceNode, ...]
    frame_lease_id: str | None          # Valid only while a reader holds the slot
    thumb_160x90_hash: int | None

    @property
    def node_map(self) -> Mapping[str, AffordanceNode]:
        return MappingProxyType({node.ref: node for node in self.nodes})

class DeviceOperator(Protocol):  # Guide sees only this read interface
    async def observe(self, *, grant_id: str, need_image: bool = False, force_ocr: bool = False) -> ObservationBundle: ...
    async def capture_deictic_anchor(self, *, grant_id: str) -> DeicticAnchor: ...
    def render_hud(self, view_model: "HudViewModel") -> None: ...
```

These types illustrate the boundary. Reject duplicate references before publishing an immutable node snapshot. Keep raw frames and encoded images with the capture owner. Resolve a lease only for an authorized reader and serialize only permitted fields. The actuator is a separate interface unavailable to Guide. Its sole entry accepts a validated, single-use dispatch permit.

| Versioned record | Required contents |
|---|---|
| TaskCapabilities | Explicit grant ID, session, user-selected sources, allowed data classes and sinks, verbs, budget, expiration and revocation |
| ActionAST | One verb, typed canonical arguments, target identity, observation key, expected effect and verification predicate |
| Approval | Request ID, validity key, exact action and payload digest, origin and destination, expiration, evidence sequence and consumed bit |
| ExecResult | Operation ID, dispatch status, accepted input count, observed postcondition, outcome and unresolved ownership |
| StepTrace | Redacted timings, generation, profile and policy versions, classification, reason code and receipt ID |
| AepMacro | Schema version, user approval for storage, scoped parameter types, guards, postconditions and committed cursor |

Use one transition priority for every state, including model recovery, awaiting input and macro playback. **Halt or peer failure** wins over **protected context or suspension**, then **revocation, resource pressure or PTT**, then **ordinary completions**. Halt and suspension forbid restart by callback. If several causes coexist, clear each explicitly. Resolve uncertain operations before admitting another effect. See [06](./06-architecture-blueprint.md) for the transition diagram.

---

### Subsystem 2 — `WatchdogProc` (`kaya/watchdog/win32_watchdog.py`)

* **Launch Contract (`-S` Direct Script Path — Zero `site.py` Dependency):**
  Spawned by `CoreHostProc` via:
  `subprocess.Popen([sys.executable, "-S", str(watchdog_script), shm_name, halt_evt_name, ptt_evt_name, str(os.getpid())])` where `watchdog_script` is the verified absolute path in `kaya/watchdog/`.
  Keep the script stdlib-only and test imports under `-S`. Validate parent identity and session before registering the hidden message window. Check all return codes, including [RegisterHotKey](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-registerhotkey). No ready acknowledgement means no actuation. Declare native argument and return types before use. In particular distinguish HANDLE results, the [MapViewOfFile pointer](https://learn.microsoft.com/en-us/windows/win32/api/memoryapi/nf-memoryapi-mapviewoffile) and the BOOL returned by [GetProcessMemoryInfo](https://learn.microsoft.com/en-us/windows/win32/api/psapi/nf-psapi-getprocessmemoryinfo).

* Register keyboard Raw Input and the emergency chord `Ctrl+Alt+Backspace`. Evaluate double Escape as a second path. Reserve `Ctrl+Shift+Space` for PTT and register `Ctrl+Alt+Y` only for an outstanding approval. Observe release of **any** chord member, loss of focus and lost-device events. Hotkey notifications alone carry no authorization.
* Register mouse button events in states 2 and 4. Use [RIDEV_REMOVE with a null target](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-registerrawinputdevices) on exit. Check x64 sizes (24-byte header, 24-byte mouse, flags at offset 4). Test real precision touchpads including [zero device handles](https://learn.microsoft.com/en-us/windows/win32/api/winuser/ns-winuser-rawinputheader). During active execution monitor manual override too. A 10 ms cursor sample and 60 px drift are supplemental signals. Never suppress a real stop during an expected move.
* Publish readiness and expected cursor before arming. Each peer monitors the other's event-loop progress and process handle. On loss of either, stop new work independently, signal the latched manual-reset `HaltEvent`, invalidate permits and request owned-input cleanup. Measure timer jitter, queue stalls and peer death separately. Do not promise guaranteed cleanup after simultaneous failure.
* Serialize watchdog stop and reset processing on the input pump. Latch the local stop immediately. Increment `watchdog_epoch` for each distinct stop, publish the reason and signal again after publication. T1 handles the epoch, cancels queued work, records in-flight effects and publishes `halt_ack_epoch`. A one-shot wait (`WT_EXECUTEONLYONCE`) must be reinstalled. Only the watchdog may reset after explicit resume, matching acknowledgement, healthy peers and no unresolved input. Re-read the epoch after rearming. On change or signal, remain halted. Exercise a second stop at every reset boundary. The reported 75 µs was one rearmed event-to-callback interval. Keep this diagnostic separate from end-to-end physical T1 measurements.
* Count PTT transitions independently of the event. Reject a stale press/release pair. No automatic restart after STOP, stale heartbeat, power suspension or lost permission.

---

### Subsystem 3 — Hybrid Perception Pipeline (`T2` MTA UIA + `T3` Warm WGC & WinRT OCR)

#### 3.1 Coordinate transforms and error budgets
1. Establish per-monitor DPI awareness v2 before GUI initialization or imports that could establish a different mode. Verify both processes. The reported laptop sample had 1920 × 1080 physical pixels and a 1920 × 1020 maximized content area.
2. Use DWM extended bounds as a cross-check. Derive the actual content rectangle from the captured frame and verified origin. Reject nonpositive extents, mismatched or stale geometry, padded points and normalized values outside 0–1000. Undo resize, letterbox and OCR scaling first. Use nearest-even rounding consistently across platforms.
3. **VLM `[0..1000]` → Physical Virtual-Desktop `(X_phys, Y_phys)`:**
   $$X_{\text{phys}} = \text{cap\_left} + \text{round}\!\left(\frac{x_{\text{norm}}}{1000.0} \cdot \max(0, \text{cap\_w} - 1)\right), \quad Y_{\text{phys}} = \text{cap\_top} + \text{round}\!\left(\frac{y_{\text{norm}}}{1000.0} \cdot \max(0, \text{cap\_h} - 1)\right)$$
4. **Physical Virtual-Desktop → Win32 `SendInput` `[0..65535]` (`MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK`):**
   Using explicit integer floor division (`//`):
   $$X_{\text{win32}} = \left\lfloor\frac{(X_{\text{phys}} - v_x) \cdot 65536 + 32768}{v_w}\right\rfloor, \quad Y_{\text{win32}} = \left\lfloor\frac{(Y_{\text{phys}} - v_y) \cdot 65536 + 32768}{v_h}\right\rfloor$$
5. **Space 4 — Physical Virtual-Desktop ↔ Qt6 (`PySide6`) Per-Monitor DPI v2 Logical DIPs:**
   Position `OverlayCanvasWindow` on the active target monitor (`hmon = MonitorFromWindow(fg_hwnd, MONITOR_DEFAULTTONEAREST)`), read physical `MONITORINFO.rcMonitor` `(mon_left, mon_top)`, and match to Qt `QScreen` $S$ (`dpr = S.devicePixelRatio()`, e.g. `1.25` on this laptop):
   $$X_{\text{qt\_global}} = S.\text{geometry}().x() + \frac{X_{\text{phys}} - \text{mon\_left}}{\text{dpr}}, \quad Y_{\text{qt\_global}} = S.\text{geometry}().y() + \frac{Y_{\text{phys}} - \text{mon\_top}}{\text{dpr}}$$
   Select the screen containing the target point. Split overlays across monitor boundaries. Validate origin and DPI again after any display change. See [Qt high DPI](https://doc.qt.io/qt-6/highdpi.html).
6. **`ZoomClick` Local Buffer Slice & Small-Window-Safe Projection:**
   Given rough `(X_phys, Y_phys)` inside `capture_rect_phys` (`cap_left, cap_top, cap_w, cap_h`) and live `bgra` `(buf_h, buf_w)`:
   * `eff_w = min(cap_w, buf_w)`, `eff_h = min(cap_h, buf_h)`; `crop_w = min(384, eff_w)`, `crop_h = min(384, eff_h)`.
   * Clamp global top-left `crop_l = min(max(X_phys - crop_w // 2, cap_left), cap_left + eff_w - crop_w)` (analogously `crop_t`).
   * **Convert to WGC buffer-local indices before slicing:** `local_l = crop_l - cap_left`, `local_t = crop_t - cap_top`; slice `crop = bgra[local_t : local_t + crop_h, local_l : local_l + crop_w]`.
   * Project refined `(x_local, y_local) ∈ [0..1000]^2` back to physical virtual-desktop space:
     $$X_{\text{phys}}' = \text{crop\_l} + \text{round}\!\left(\frac{x_{\text{local}}}{1000.0} \cdot \max(0, \text{crop\_w} - 1)\right), \quad Y_{\text{phys}}' = \text{crop\_t} + \text{round}\!\left(\frac{y_{\text{local}}}{1000.0} \cdot \max(0, \text{crop\_h} - 1)\right)$$

The normalized grid has 1,001 positions per axis. In offline nearest-grid round trips, 919 of 1,920 x positions lost precision. The separate absolute-input formula passed the tested ideal floor inverses. Verify actual pointer placement and target containment on mixed-DPI and negative-origin desktops. Reject a proposed hit if the error margin touches another control.

#### 3.2 `T2` — Isolated COM MTA UIA Worker (`kaya/perception/win32_uia.py`)
* Initialize COM MTA on T2. Test `IUIAutomation2` with 250 ms connection and 400 ms transaction timeouts. A [provider timeout](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomation2-get_transactiontimeout) differs from the trial 250 ms whole-observation deadline. Reserve a single slot before enqueue. When a caller expires, discard stale results and release the slot only when the worker finishes. A stuck worker disables dependent operations. Verify [COM initialization and cleanup](https://learn.microsoft.com/en-us/windows/win32/api/combaseapi/nf-combaseapi-coinitializeex) on the calling thread, including the first import of comtypes. Do not rely on another thread's import. Balance each successful initialization including `S_FALSE`. On `RPC_E_CHANGED_MODE` fail the worker setup. Never silently switch the Qt thread’s apartment.
* Exclude the host, watchdog, overlay and all agent-owned windows from candidate targets. Check process and window lifetime independently of visible names.
* Cache 13 [SDK properties](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-control-pattern-availability-propids) in the base observation.
  * Properties: `Name (30005)`, `AutomationId (30011)`, `HelpText (30013)`, `ControlType (30003)`, `BoundingRectangle (30001)`, `ProcessId (30002)`, `HasKeyboardFocus (30008)`, `IsEnabled (30010)`, `IsOffscreen (30022)`, `IsPassword (30019)`, `IsInvokePatternAvailable (30031)`, `IsValuePatternAvailable (30043)`, `IsScrollPatternAvailable (30034)`.
* Keep COM elements on T2. Return only approved values. Fetch focused element, password evidence, ancestry and popup ownership separately from ranked model nodes. Include meaningful parents, panes and custom or virtualized controls. For actions, freshly query writable state, patterns, focus and identity on T2. Invalidate the element cache on source or generation change.
* Before reading selection, UI text, titles, addresses or pixels, enforce [chapter 05](./05-safety-and-security.md) source scope. Known protected or unsupported sources yield no content. If transient inspection is explicitly permitted, isolate it until the current observation clears content checks. Missing evidence stays UNKNOWN. No raw content may reach history, HUD, inference or telemetry on that path.
* When authorized, locate the address control in verified browser chrome outside Document (50030). For the tested browsers try `GetCurrentPattern(UIA_ValuePatternId).QueryInterface(IUIAutomationValuePattern)` on T2. The alternate `GetCurrentPatternAs` path failed in the probe. Reject stale elements, unsupported patterns and failed casts. Leave `fg_verified_origin` empty when only scheme-less display text is available, and place the raw Omnibox string only in `fg_display_address` so domain and auth denylists can still increase restriction on Chrome/Edge/Brave without ever granting trust or authorizing `open`. Keep scheme, host, port and wrapper distinct. Validate separately from launch. Unwrap `view-source:` only for additional screening. Treat internal pages, user information, malformed ports, missing schemes or ambiguous origins as ineligible for automatic navigation. Check fragment routes and unchanged-title dialogs. URL and OCR heuristics may increase restriction but never grant clearance. Test `about:blank`, `about:logins`, `brave://wallet`, `localhost:3000/login`, IPv6, invalid ports, Unicode and ASCII forms of the same host, `/#/login` and the benign `/author`. [Parsing alone does not validate a URL](https://docs.python.org/3/library/urllib.parse.html#url-parsing-security).

#### 3.3 `T3` — Non-Blocking Per-HWND WGC & WinRT 1080p OCR (`win32_vision.py`, `win32_ocr.py`)
1. Start per-window capture only after scope and display checks. Verify HUD exclusion on the active path. [Secondary windows](https://learn.microsoft.com/en-us/uwp/api/windows.graphics.capture.graphicscapturesession.includesecondarywindows?view=winrt-26100) may be clipped. Require independent consent and valid bounds before any monitor acquisition. A later crop cannot undo excess collection.
2. Validate [ContentSize](https://learn.microsoft.com/en-us/windows/uwp/audio-video-camera/screen-capture), mapped dimensions, pitch and pixel format against the pinned wrapper. Reject clipped or inconsistent frames. Publish source, generation, sequence, QPC timestamp, origin, transform, dimensions and slot as one record. Reject mixed observations outside the measured freshness and skew limits.
3. Copy into a free owned slot and promptly return the native frame. Pin each leased slot through OCR, inference or crop use. Drop input when both slots are borrowed. Bound resolution and total bytes before allocating. Invalidate late callbacks, stop outside callback locks and await worker completion before restart. A timeout suspends vision. A fixed delay cannot prove teardown.
4. For desktop WinRT OCR establish [supported package identity](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr?view=winrt-26100), installed languages and actual maximum dimension. Budget for the [deep bitmap copy](https://learn.microsoft.com/en-us/uwp/api/windows.graphics.imaging.softwarebitmap.createcopyfrombuffer?view=winrt-26100). Close the bitmap in a completion path. Check all protection evidence before overlap deduplication or the 100-word cap. On cancellation revoke access immediately, then clear owned storage when the last consumer releases it.
5. Prefer a sufficient scoped UIA observation. Use OCR or an image only when the task or safety check requires it and the source permits it. Evaluate 220 ms and 250 ms total caller deadlines for dense OCR. Subtract queue and earlier work from each deadline. An expired call cancels the turn and invalidates late data. Never skip a required detector to meet the 175 ms performance target.

---

### Subsystem 4 — Model service, request contract and conditional grammar

#### 4.1 Separate CUDA and CPU profiles
Keep `D:\Models\AutoControl\bin\cuda` and `bin\cpu` separate, with models in `weights`. Record the exact release, hashes, runtime DLLs, model, matching projector, tokenizer and template. Test a CPU-only search path without CUDA libraries. Start only an owned child in a kill-on-close Job Object. Never terminate the user's applications.

1. Before loading, check AC state and available memory. On AC evaluate the reported 4B CUDA path first when admitted. The 2B alternative needs its own verified artifacts and measurements. Battery starts text-only on 0.8B CPU without WGC, NVML or CUDA initialization. Unknown power selects the conservative path. On downgrade release the previous model first. Use distinct preload and steady-state thresholds, hysteresis and a terminal unavailable state.
2. Bind to numeric loopback with a session-specific credential and an available port. Verify the owning process and expected endpoint before sending any content. Disable proxy inheritance, redirects, public routes and content logging. Validate Host, origin and authentication on exposed HTTP interfaces. If the chosen build lacks the required controls, restrict it to isolated synthetic fixtures until mediated.
3. Capture binary help and test a real launch for each profile in [08](./08-bottleneck-solutions.md). After [admission](./03-hardware-and-models.md), trial 4,096 positions on CPU or 8,192 on AC GPU, one slot, prompt caching and Jinja. Check `default_generation_settings.n_ctx` and `modalities.vision` in [server properties](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/server-context.cpp#L5599-L5615). Validate the actual image path on GPU and reject images on the CPU profile. Pin help output and source revision to the binary. Moving upstream links are references only. Omit `--no-mlock` on b13721. The CPU 8,192-position run used 976.6 MB. Measure the smaller trial before relying on it. Test overflow, refusal and task quality at each context size.

#### 4.2 Request, response and reuse

* Use `/v1/chat/completions`, `stream=false`, `id_slot=0` and `cache_prompt=true` as the reference contract. For System 1 test `enable_thinking=false` under `chat_template_kwargs`, dynamic grammar, `logprobs=true`, `top_logprobs=5`, `post_sampling_probs=false` and a 96-token ceiling. Verify selected token bytes and scores. [Streaming deltas can include probabilities](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/server-task.cpp#L1156-L1164). Never execute partial output.
* For System 2 test thinking enabled without grammar, 256 reasoning tokens within 352 total, using the pinned [request parser](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/server-common.cpp#L1623-L1635). Parse only a complete final answer. Reject leaked reasoning, truncation, extra commands and invalid finishes. Recovery cannot resolve missing consent or repeat an uncertain effect.
* Keep four segments in order — fixed system instructions, explicit user goal, verified redacted history, then current scoped permissions and clearly delimited untrusted observation. Immutable data may still be untrusted. Never compact away grants, revocations or unresolved operations. Keep the authoritative ledger outside model text.
* Count the full rendered template, multimodal chunks, delimiters, possible recall/crop and response reserve. Compact eligible history or refuse before overflow. Half the UTF-8 length is unsafe as a token ceiling. Compare reuse to cold calls after prefix edits, changed images and recovery. Schedule foreground requests ahead of optional calibration calls. Reject stale responses and bound queue age. The 882 tokens reported for one 720p input are a regression reference for that configuration only.

#### 4.3 Dynamic Per-Step GBNF Compiler (`kaya/brain/gbnf.py`) & `conformal.py`
Emit one complete command per response. Compile from actual IDs and capabilities of this observation. Reject unknown modes and unsupported platforms. Omit rules and references together. Validate the full parse, canonical arguments, target membership, policy and finish reason even when sampling used a grammar.

**Worked example.** For `#1` button, `#2` editable field and `#3` scrolling pane, the following illustrative non-Guide subset has exactly one editable and one scrollable ID. Numbering from the counts would incorrectly select `#1` for both.

```gbnf
root ::= (click | set | scroll | ask) "\n"
click ::= "click " target
target ::= "#1" | "#2" | "#3"
set ::= "set " editable " " safe-text
editable ::= "#2"
scroll ::= "scroll " scrollable " " ("-1" | "1")
scrollable ::= "#3"
ask ::= "ask " safe-text
safe-text ::= [^\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]{1,400}
```

| Family | Generation and validation |
|---|---|
| Guide | Only `mark`, `say`, `wait`, `ask`, `done` and an authorized visual refinement. No actuator, file enumeration, recall or implicit hover. Use a node or a positive-area rectangle inside the image. Give `mark` a dedicated label rule excluding the pipe character (`\x7c`), control characters and line breaks. Validate again after decoding. |
| Other modes | Allow the non-effectful responses except `mark` and add only the [06 vocabulary](./06-architecture-blueprint.md) supported by the adapter, user scope and current observation. `done` requires independently verified success. |
| Targets | Use immutable `#1` through `#80` and `@1` through `@100` subsets, possibly sparse. Compare parsed IDs exactly (`@1` differs from `@17`). OCR boxes and pixels alone do not identify an editable field. Without vision omit coordinates, swipe, zoom and visual recall. Require a known scrollable target. |
| Text and keys | Bound decoded text to 400 code points plus a byte limit. Reject unsafe controls including tab and bidi overrides. Use a platform allowlist. On Windows, order modifiers as `ctrl`, `alt`, `shift`, `win` and spell `delete` in full. Deny `ctrl+alt+backspace`, `ctrl+shift+space`, `ctrl+alt+y`, `ctrl+shift+delete` and OS-reserved chords even when a listener is inactive. `fill` is disabled. |
| Files | Exact per-verb JSON fields from chapter 06. Reject duplicate, missing, extra or wrongly typed fields before path resolution. Validate decoded escapes and size. File capability defaults off. |
| Time and history | One cancellable wait of 100–2,000 ms subject to task time budget. Offer recall only for retained authorized steps in range 1–30. |

Test the actual grammar engine, Python parser and mobile equivalent with shared valid and invalid fixtures. Include sparse and maximum IDs, empty sets, conflicting labels, truncation and Unicode. [240 presence combinations](./08-bottleneck-solutions.md) passed structural checks on the supplied prototype but missed the wrong-ID case. Maximum observed size was 4,915 bytes in the populated sweep. Compare bounded repetitions with parser-enforced caps using [upstream grammar guidance](https://github.com/ggml-org/llama.cpp/blob/master/grammars/README.md). The six HTTP successes in [12](./12-slice0-hardware-feasibility-results.md) exercise another layer. Use one prompt example per line. Reject copied separators in display labels without altering authorized literal values.

**ZoomClick.** At most one 384 px crop from the same authorized frame. Preserve original intent and button. Refinement may improve a point, return a Guide mark or abstain. It cannot create permission to click. Recheck identity after refinement. A changed scene invalidates the crop. Pair optional shadow queries only with verified target regions. Test score coverage under the deployed action selection process in chapter 10.

---

### Subsystem 5 — Authorization ledger and deterministic policy

Apply [05](./05-safety-and-security.md) before observation and again before every effect. Derive candidate scopes from the request, show them in trusted UI and store only explicit grants. An app alias, URL, title, anchor, microphone transcript or inferred folder alone grants nothing. Check the permitted source, data class, destination, purpose and remaining budget together. Revoke on task end, expiry or material context change.

1. Hard denial for unsupported commands, protected surfaces, reserved keys and prohibited targets takes precedence over approval. Unresolved identity, ambiguous outcome, unreadable protection state or missing permission requires handoff. A new grant requires a new observation.
2. Guide is observer-only. Smart Assist may admit a proven transient or reversible operation within scope. Scoped Auto adds explicitly selected, recoverable file operations. A known external commitment requires separate approval and a supported verifier. Classify by consequence. Pressing Enter, activating a link, editing an auto-saving field or merely hovering can commit an effect.
3. Inspect visible text, localized role, automation ID, help, destination and structural context. Use separate comparison and display strings. A tooltip or benign label cannot prove permission. If already allowed and demonstrably transient, a single hover probe may wait up to 600 ms before a new observation. Match owner and control identity, never proximity alone. In Guide or on remaining doubt, let the person act.
4. For `open` permit only a configured, verified application alias with no additional arguments or a separately authorized HTTP(S) destination. Validate absolute origin, scheme, canonical host, internationalized names and port. Reject credentials, control characters, local or network paths, unknown handlers, scripts and wrappers. Resolve the [effective default](https://learn.microsoft.com/en-us/windows/win32/api/shobjidl_core/nf-shobjidl_core-iapplicationassociationregistration-querycurrentdefault) for that scheme, verify installation identity and use tested browser-specific arguments with `shell=False`. No registry command parsing or catch-all launch. Recheck the actual profile and final origin after redirects.

---

### Subsystem 6 — Dispatch, verification and file recovery

**Single admission point.** Give every intended effect a stable operation ID across System 1, System 2, macros and retries. Serialize admission and record a pending receipt before release. On the actual dispatch thread, check both leases, validity key, scope, expiry, approval, foreground window lifetime, document or tab, focused control, enabled state, hit ownership, modal stack and target bounds. Repeat after any await, overlay move or UI transition. PID equality alone fails for two fields in one browser. Unknown identity means no dispatch.

**Crash boundary.** Persist the required intent before consuming the permit. Repeat final checks after the write acknowledges, even for a previously valid decision. A recovered pending record by itself is insufficient to establish non-release. Default to unknown and reconcile. [RIFL](https://web.stanford.edu/~ouster/cgi-bin/papers/rifl.pdf) relies on the effect and completion record being committed atomically. An arbitrary third-party GUI offers no such guarantee. Measure submissions and application outcomes separately. See the [synthetic interruption cases](./13-engineering-and-verification.md).

**Delivery.** Use UIA Invoke only for a matching default action. Preserve right, double and explicit gesture semantics or refuse them. Prefer a verified writable non-password ValuePattern for field changes. For a supported [SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput) path, preflight user-held keys, journal intended transitions and capture the accepted count. Keep a scalar's UTF-16 units together. Recheck focus and cancellation between units of work. Never release keys or buttons held by the person. Elect exactly one cleanup owner across both processes. Partial or ambiguous acceptance halts further input and exposes residual risk. No click-plus-type `fill` primitive.

| Receipt state | Permitted transition |
|---|---|
| Prepared, provably not released | Cancel or validate anew with fresh evidence |
| Released or possibly released | Observe the intended postcondition without issuing another effect |
| Verified | Commit once, advance task or macro cursor, invalidate observation |
| Known failure without effect | Replan within remaining budget after a fresh check |
| Partial or unknown | Enter RECONCILING. On timeout, show uncertainty and hand off. Never auto-repeat. |

A COM timeout can accompany a successful modal opening. Do not follow it with a physical click. Compare a specific expected change against a recorded prior state. A thumbnail difference or existing file alone cannot establish success. Recovery from a crash starts disarmed. Persist minimum protected receipts before enabling effects that require crash recovery. If persistence is unavailable, deny those capabilities.

**File transactions.** Check independent list/read, create, replace and removal grants on canonical object and parent identities. A move needs removal authority. Revalidate immediately before mutation. Reject ambiguous links, junctions, alternate streams, remote roots, unsupported filesystems, sandbox escapes and changed destinations. Default to no clobber. Stage recoverable changes within quota, record original identity and content verification data, verify copies before removal and record each item separately. Refuse irreversible trash fallback. Stop on conflict, disk full or lost journal. Recover in reverse order only when current identity and contents still match the recorded result. Preserve intervening user edits.

---

### Subsystem 7 — Guide overlay and trusted confirmation UI

Keep `OverlayCanvasWindow` passive and nonactivating, with per-monitor rendering. Use a separate interactive `ControlPillWindow` with clear STOP and stable, keyboard-accessible confirmation. A 420 × 160 surface and 260 × 48 collapsed pill are layout experiments. Provide high contrast, reduced motion, persistent details, localization and assistive access. Never move an open confirmation under the cursor.

**Ambient, tray-first UX.** When idle, KAYA renders `0` pixels on screen and lives quietly in the Windows System Tray. When summoned, `ControlPillWindow` appears as a slim bottom-right non-activating micro-sliver (`WS_EX_NOACTIVATE`) that auto-fades back to invisible after completion, saving unread lookup results to the tray. Guide highlights use a quiet 2 px outline that retires immediately on user click. Approval cards expand in the bottom-right corner only for genuinely committing actions and collapse immediately after a decision. During fullscreen video or games, KAYA stays silent and never steals focus.

Decode signed coordinates in WM_NCHITTEST. Validate true hit regions across processes because [HTTRANSPARENT](https://learn.microsoft.com/en-us/windows/win32/inputdev/wm-nchittest) covers same-thread forwarding. Set and read back display affinity on both handles after show, DPI changes or recreation. Verify the actual captured result. Suspend affected capture on failure. [Affinity has limits](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowdisplayaffinity). Reproduce zero alignment error and zero visible test-marker pixels at 125% with an inclusion control, then retest mixed DPI, movement and handle recreation.

Present exact source, effect, payload preview, recipient, scope, expiry and denial option in application-owned UI. Bind mouse and keyboard decisions to the same fresh request. Require completed interaction begun after display, matching evidence and current validity at consumption. Handle event reordering and reject ambiguity. Consume once with dispatch. Reject stale decisions after focus change, restart or cancellation. Raw Input timestamps and custom painting alone cannot authenticate a person. Guide clicks must never serve as approval.

---

### Subsystem 8 — Push-to-talk commands and optional keyword stop (`T4`, `kaya/voice/`)

* PTT interrupts admission on chord down. Resolve pending effects before acting on any new request. Keep hardware STOP active throughout. Capture an anchor only within an existing read grant. If the target changes, ask again. Close the microphone on release, loss of permission or interruption. Decode the final command once. Show the selected endpoint and live listening state. Exclude loopback and pseudo-inputs. Require a confirmed microphone route and cancel on loss or unexpected device or Bluetooth profile change.
* Hands-free stop is a separate opt-in listener during supported active work. Repeat the Moonshine-Tiny English INT8 PTT probe first. Measure the full host with 8 s and 15 s caps. Refuse truncated commands. Evaluate Moonshine v2 and streaming KeywordSpotter separately. A 32 ms command decode mean measures neither recognition accuracy nor live interruption. A candidate pauses immediately. Confirm the phrase separately and require explicit resume after a stop. A keyword match cannot distinguish `stop` from the start of `stop the video`. Keep speech separate from authorization.
* For command comparison apply NFKC, map whitespace to spaces **before** removing other controls, separate punctuation, case-fold and collapse spaces. Test `Stop.`, `ＳＴＯＰ！`, `please\tstop` and `stop\nnow`. Support standalone stop, stop now, abort, halt, auto stop and wait stop with optional please. Exclude cancel and longer commands. Preserve original dictated payload. Reject empty, nonfinite and truncated input. See [08](./08-bottleneck-solutions.md) for memory tests.
* **Conversational replies and optional local TTS.** Multi-turn text/caption conversation runs in Slice 1–2 with zero execution authority (all OS effects still pass through Policy Shield). Slice 4 may add an opt-in CPU-only local neural TTS backend (e.g., `sherpa-onnx` Piper or Kokoro INT8, `0 MiB` VRAM) with instant PTT barge-in that immediately mutes playback on chord down; verify its incremental working set inside the simultaneous host memory budget before enabling.
* **Opt-in wake word (`"Hey KAYA"` / `"Hi KAYA"`).** Slice 4 may add an opt-in CPU-only streaming `sherpa-onnx` Zipformer `KeywordSpotter` (with `Silero VAD`, `0 MiB` VRAM) controlled by a 1-click System Tray toggle (default PTT-only until enabled). Require a two-word wake phrase (`"Hey KAYA"` / `"Hi KAYA"`) to limit false wakeups from video or ambient speech, open the non-activating micro-sliver without stealing focus, pause detection while local TTS speaks, and never allow wake-word speech to bypass physical approvals or hardware STOP. Measure false wakeups per hour and incremental RAM inside the simultaneous host budget.

---

### Subsystem 9 — Encrypted RAM Ring Buffer (`M_t`), Flight Recorder & Tracing-JIT AEPs (`kaya/memory/`)

1. **Optional image history.** Default off. With explicit permission retain at most 30 authorized steps in a byte- and age-bounded RAM ring using a maintained ChaCha20-Poly1305 implementation and session keys. Resolve `recall k` only within the current task and clearance. Recheck before display or inference. Remove expired entries and invalidate on revocation. Release raw, staging and derived buffers in all completion paths. Account for native copies and server caches. Do not promise secure erasure of OS-managed copies.
2. **StepTrace.** Keep a bounded metadata-only RAM log. No automatic disk flush on completion, error or halt. Explicit export redacts content, paths, URLs and identifying fields, with retention and deletion controls. A hash chain alone cannot establish provenance or reconstruct an observation. Use separate consented or synthetic replay fixtures.
3. **AEP macros.** Require deliberate recording and review, versioned typed parameters, approved storage and revocation. DPAPI protects stored data under user credentials. It cannot authenticate the macro's author. Treat loaded steps as untrusted proposals. Resolve targets and permissions anew. Advance only on a verified receipt. Replan from the committed cursor when a guard fails before dispatch. Reconcile a possible prior effect first.

---

### Subsystem 10 — Standalone Android 14–16

Share schemas and negative fixtures, with Android-specific capability discovery. Review distribution and permissions in [04](./04-os-internals-windows-android.md). Implement local policy and interruption before live input.

* Match display, package, window, user profile and rotation. Inspect keyboard regions including floating or split keyboards. Treat secure, permission, installer, admin and unknown surfaces as unavailable. Before each gesture check for user interaction and revalidate the target. Verify the application outcome independently of callbacks.
* Route all screenshot attempts, including retries, through one monotonic scheduler at least 1,000 ms apart. Coalesce compatible requests. Capture only authorized windows. Drop late results and close [hardware buffers](https://developer.android.com/reference/android/accessibilityservice/AccessibilityService.ScreenshotResult) even if wrapping throws. Scale and compress on a bounded worker with aspect ratio and inverse transform retained.
* Test Kotlin plus NDK inference in a non-exported `:inference` service, 4,096-position context, CPU first and Vulkan after device validation. Bound IPC bytes, carry typed request and generation IDs, serialize model use and drain before unload. Handle client death, service death, stale replies, failed rebind and thermal shutdown. Restart disarmed. Process separation cannot guarantee uptime. No automatic LAN fallback.

---

## 5. Proposed repository layout and dependencies

### 5.1 Repository File Map (`d:\PP\AutoControl`)
```text
d:\PP\AutoControl\
├── pyproject.toml                      # uv Python 3.12 project, pinned wheels, ruff, mypy, pytest
├── uv.lock                             # Deterministic wheel lockfile
├── AGENTS.md                         # Coding and verification rules
├── docs/                              # Research, contracts, component probes and offline verification
├── spec/                               # Shared language-neutral contracts (Windows & Android)
│   ├── dsl_grammar.gbnf.tmpl           # Dynamic System 1 GBNF template
│   ├── dsl_test_vectors.json           # 60+ canonical valid/invalid DSL -> AST test vectors
│   ├── policy_rules.json               # Effect lattice, multilingual verbs, app aliases, denylists
│   ├── binary_manifest.json            # Exact binaries, models, templates and hashes
│   └── prompts/
│       ├── system1_act.txt             # Immutable Segment 1 prompt (shared by Sys1 & Sys2!)
│       └── system2_verify.txt          # Segment 4 recovery rubric appended on SYS2_RECOVER
├── kaya/                        # Windows Phase 1 Python 3.12 Package
│   ├── __main__.py                     # Line 1 DPI-v2 init -> CLI / daemon entrypoint
│   ├── config.py                       # Settings, D:\Models\AutoControl\{bin\cuda,bin\cpu,weights}, SHA-256
│   ├── platform_win32.py               # OS adapter and session-owned resources
│   ├── core/
│   │   ├── admission.py                # Implemented offline headroom calculation
│   │   ├── replay.py                   # Implemented single-operation fixture model
│   │   ├── schemas.py                  # Canonical structs, 5-level EffectLevel, RuntimeState, DeviceOperator
│   │   ├── coords.py                   # 4-space DPI/DWM/Win32/Qt/ZoomClick coordinate transforms
│   │   ├── statechart.py               # State transitions, epoch checks and scoped PTT interruption
│   │   └── orchestrator.py             # T1 asyncio loop consuming DeviceOperator, HaltWaitHandle & HostPlatform
│   ├── watchdog/
│   │   ├── shm.py                      # 128-byte WatchdogShm + HaltWaitHandle (WT_EXECUTEONLYONCE)
│   │   └── win32_watchdog.py           # Independent stop, event registration and liveness
│   ├── perception/
│   │   ├── operator_win32.py           # Concrete Win32 DeviceOperator implementation
│   │   ├── operator_replay.py          # Deterministic OfflineReplayOperator for tests
│   │   ├── win32_uia.py                # T2 COM MTA IUIAutomation2 + thread-local (obs_id, Element*)
│   │   ├── win32_vision.py             # T3 scoped WGC, optional warm session and crop
│   │   └── win32_ocr.py                # Hardened 1080p WinRT OcrEngine + UIA IoU deduplicator
│   ├── brain/
│   │   ├── server_manager.py           # Isolated bin\{cuda,cpu}\llama-server.exe Job Object and power-aware selection
│   │   ├── gbnf.py                     # Per-observation eligible ID sets
│   │   ├── dsl_parser.py               # Canonical DSL -> ActionAST parser (Sys1 & Sys2 post-think)
│   │   ├── prompt_builder.py           # Template and multimodal accounting
│   │   ├── client.py                   # HTTP/1.1 non-streaming logprobs Sys1 & Sys2 client
│   │   └── conformal.py                # Temperature scaling + Split Conformal ZoomClick gate
│   ├── safety/
│   │   ├── sanitizer.py                # Separate review and comparison representations
│   │   ├── ledger.py                   # Zero-LLM TaskCapabilities, Escrow check, pinned AuthLedger
│   │   └── policy_shield.py            # Consequence, scope and supported semantics
│   ├── execution/
│   │   ├── win32_input.py              # Modal-safe UIA Invoke/SetValue + surrogate-safe SendInput
│   │   ├── loop_breaker.py             # Receipts and postconditions before retry
│   │   └── saga.py                     # Scoped fs tools, Recycle-Bin delete, undo staging & SagaLog
│   ├── voice/
│   │   ├── audio_devices.py            # Verified microphone route and device-loss handling
│   │   └── stt_worker.py               # PTT on release and optional keyword detection
│   ├── memory/
│   │   ├── ring_buffer.py              # ChaCha20-Poly1305 RAM-only M_t archive + buffer zeroing
│   │   ├── flight_recorder.py          # Redacted RAM metadata and explicit export
│   │   └── aep_store.py                # Tracing-JIT AepMacro store, guard matcher & deoptimizer
│   └── ui/
│       ├── overlay_canvas.py           # Passive Guide marks and feedback duration trials
│       └── control_pill.py             # STOP and single-use approval
├── tests/
│   ├── unit/                           # Pure deterministic tests (<2s total, 0 GPU, 0 live clicks)
│   ├── replay/                         # Synthetic or separately consented fixtures
│   ├── security/                       # Automated T1..T12 red-team & invariant suite
│   └── bench/                          # Tier A (10), Tier B (40-50), Tier C (20) harness
└── android/                            # Phase 2 Kotlin + NDK llama.cpp Gradle project
```

### 5.2 Candidate dependencies for CPython 3.12 x64
* **Runtime (`pyproject.toml`):** `comtypes>=1.4`, `windows-capture>=2.0.1` *(2.0+ required for `window_hwnd` & `NativeMappedFrame`)*, `winrt-runtime`, `winrt-Windows.Media.Ocr`, `winrt-Windows.Graphics.Imaging`, `winrt-Windows.Storage.Streams`, `winrt-Windows.Globalization`, `numpy>=2.0`, `opencv-python-headless>=4.10`, `PySide6-Essentials>=6.8`, `httpx>=0.28`, `sherpa-onnx>=2.0.0`, `sounddevice>=0.5`, `nvidia-ml-py>=12.560`, `cryptography>=44.0`, `send2trash>=1.8`, `msgspec>=0.19`.
* The temporary uv 0.12.22 resolver experiment on CPython 3.12.15 selected two overlapping OpenCV distributions with the old override. Prefer one supported distribution. If using headless with `windows-capture==2.0.1`, retain the direct headless requirement and apply the following [root uv exclusion](https://docs.astral.sh/uv/reference/settings/#exclude-dependencies). Document the unmet distribution name and test imports plus actual frame conversion in a clean environment.

```toml
[tool.uv]
exclude-dependencies = ["opencv-python"]
```

* Resolve for Windows x64 with `uv lock --no-build`, review the lock and test `uv sync --locked --no-build` from scratch. Compatible ABI3 wheels are allowed. Verify the selected packages and hashes. A frozen sync alone skips the freshness check. Keep the development wheel test distinct from any packaging toolchain.
* **Dev/CI:** `pytest`, `pytest-asyncio`, `ruff`, `mypy`.

---

## 6. Implementation order and exit evidence

No slice has completed integrated acceptance. The table governs sequencing. Recheck earlier gates whenever an integrated component changes their assumptions. Synthetic Slice 1 policy and replay work may proceed alongside Slice 0. Keep promotion and all live capabilities gated by the evidence below.

**Slice 0 order.** Run the standard-library fixtures first. Then verify the pinned environment (clean single-OpenCV install), typed read-only telemetry adapter, resource attribution and a bounded child supervisor with independent cancellation. Once those pass, Slice 0 exits into Slice 1 and read-only Slice 2 Guide. Heavy statistical pilots (200-case grounding pilot, 299-trial physical `T1` P99 bounds, foreground scrolling/typing/video contention suite, and optional `2B` model comparisons) are **Slice 3+ promotion gates** before enabling autonomous effects. Compare admitted CPU and GPU profiles separately. A failed or skipped profile stays disabled. No input injection, production capture or unbounded stress in these probes.

| Slice | Deliverable | Evidence to advance |
|---|---|---|
| 0 | [Offline fixtures](./13-engineering-and-verification.md), telemetry, bounded supervisor, model and grammar probes | Single OpenCV installation, typed ABI checks, bounded supervisor tests, pressure refusal, confirmed child cleanup, admitted profiles and fallback, cold/warm correctness and resource traces. No desktop effects. |
| 1 | Policy, state machine, watchdog, fake operators and receipts | Adversarial event order, blocked stale and duplicate actions, restart reconciliation, one-shot approval and owned-input tests |
| 2 | Read-only Windows Guide | Consenting fixture, exact target IDs, ground-truth regions, verified highlights at mixed DPI, detector loss, same-process popup, no injected events including cleanup, scoped capture tests |
| 3 | Bounded Smart Assist | One reversible toggle in a disposable app. Then separately gate file scope and recovery. Run applicable Windows T1–T9 and T11–T12, the foreground responsiveness baseline, and heavy statistical pilots (200-case grounding pilot, 299-trial physical `T1` P99 bounds, optional `2B` comparison) before autonomous effects. |
| 4 | PTT, opt-in `"Hey KAYA"` wake word, optional keyword stop, recall and macros | Independent tests followed by combined contention, privacy, simultaneous host peak, thermal, endpoint-loss and interruption tests. Re-run all applicable earlier gates. |
| 5 | Standalone Android | Distribution decision, ABI, local stop and policy first. T10 and applicable safety, lifecycle and device tests before live use. |

### Build invariants

* `mypy --strict` + `ruff check` clean across 100% of `kaya/`.
* Keep platform imports in explicit adapters. Test direct and indirect imports from core, safety, brain and memory. The platform layer owns native handles, registration, storage and process lifetimes.
* Give each resource one writer. Thread `T0` owns Qt widgets. `T1` owns the state machine, `AuthLedger`, `SagaLog` and `WatchdogShm` line 0. `WatchdogProc` owns line 1. `T2` owns all `IUIAutomationElement*` pointers. Thread labels in this chapter are independent of the safety test IDs in chapter 05.

**Evidence.** Run unit and property checks, deterministic replay, live acceptance and [paired benchmarks](./10-methodology-intuitive-scientific-engineering.md) separately. Record configuration, workload, sample count, failures, missing tests, resource peaks and confidence intervals. Use [T1–T12](./05-safety-and-security.md) as the safety register. A skipped test cannot certify a feature.

## 7. Degraded operation

| Event | Immediate behavior | Recovery condition |
|---|---|---|
| UIA stalled or OCR unavailable | Cancel dependent admission and discard stale work | Fresh independent evidence sufficient for that capability |
| Window closed, resized or excluded incorrectly | Invalidate frame leases and dependent actions | New permitted session with verified geometry and HUD exclusion |
| Unknown action outcome | Preserve pending receipt and block retry | Independent reconciliation or explicit manual resolution |
| Watchdog or core lost | Stop dispatch, reconcile owned input | Fresh handshake, healthy leases and explicit restart |
| Unplug or model loss | Suspend the turn, release old model and reassess power | Verified compatible profile and new observation |
| Protected surface, fullscreen game or anti-cheat conflict | Suspend observation and effects. Enter SUSPENDED_GAME for the game case. | Context cleared, fresh grant and explicit resume |
| Budget exhausted, unknown authority or ambiguous target | Hand off with a redacted explanation | New authorized task or corrected scope within budget |
