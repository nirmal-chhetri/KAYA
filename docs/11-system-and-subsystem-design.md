# 11 — Complete System, Subsystem & Engineering Development Specification

**Last updated:** December 26, 2026  
**Status:** Production Engineering Specification — Multi-Pass Verified (Authoritative Spec for Slices 0–5)  
**Companion Docs:** [05-safety-and-security.md](./05-safety-and-security.md) · [06-architecture-blueprint.md](./06-architecture-blueprint.md) · [08-bottleneck-solutions.md](./08-bottleneck-solutions.md) · [10-methodology-intuitive-scientific-engineering.md](./10-methodology-intuitive-scientific-engineering.md)

This document is the **authoritative, implementation-ready system and subsystem design** plus our **end-to-end engineering and development playbook** for **AutoControl**. Every process boundary, shared-memory byte offset, Win32/COM/WinRT API quirk, coordinate equation, dynamic GBNF rule, `llama-server` wire contract, security check, and test gate is specified so an engineer can build Slices 0–5 directly without guessing.

---

## 1. System Intent, Hard Constraints & Anti-Goals

### 1.1 Intent & High-ROI Product Wedge
Build a **100% local, zero-cloud-API, full-duplex collaborative computer-use agent** for **Windows 11 (Phase 1)** and **Standalone Android 14–16 (Phase 2)** anchored around four workflows where local 2B–4B models genuinely outperform manual effort:
1. **Interactive Guide Mode (First-Class Product Feature):** Live visual pointing/highlighting (`mark`) through unfamiliar menus and sensitive web portals with **zero input injection** and zero account/security risk.
2. **Reflex Co-Pilot (< 1 s):** Deictic Push-to-Talk (*"Put-That-There"* cursor/selection anchor + short voice/text command) for instant form fills, navigation, and settings changes.
3. **Bounded Batch Chores:** Scoped local file organization (`fs` primitives), PDF/OCR field extraction, and cross-app copy-free transfers backed by Recycle-Bin + Saga rollback.
4. **Tracing-JIT Personal Macros (AEPs):** Compiling verified multi-step routines into `< 200 ms` guarded macros (`FAST_JIT`) that deoptimize cleanly back to the VLM when an app UI changes.

### 1.2 Verified Host Baseline & Hard Engineering Constraints
Measured directly on the target laptop (Dec 25, 2026):
* **GPU:** NVIDIA GeForce RTX 4050 Laptop (`6,141 MiB` total, `5,550–5,755 MiB` free live, Driver `610.91`, `P8` idle at `1.98 W`, `80–120 W` active TGP).
* **CPU / iGPU:** AMD Ryzen 7 7840HS (8C/16T, AVX-512) + Radeon 780M iGPU (handles Windows DWM compositing; CPU AVX-512 runs `0.8B` battery mode while keeping RTX 4050 in `0 W` ACPI `D3cold`).
* **System RAM:** `15.29 GB` DDR5-5600 with **`~2.5 GB` free live** under normal desktop load → **AutoControl's entire host footprint (`WatchdogProc` + `CoreHostProc` + STT + HUD) MUST stay `<= 450 MB` RSS**, and `llama-server` MUST have **0 MB WDDM Sysmem Fallback spill**.
* **Display:** `1920×1080` physical @ **`125%` DPI scaling** (`1536×864` logical; `DWMWA_EXTENDED_FRAME_BOUNDS` verified at `1920×1020` maximized above `60 px` taskbar).
* **Toolchain Constraint (Zero Local C/Rust Compiler Requirement on Windows):** Neither `cl.exe`, `gcc`, nor `rustc` is on PATH. Every Windows Phase 1 component MUST install and run cleanly using **prebuilt `uv` Python 3.12 (`cpython-3.12.15`) binary wheels** + official prebuilt **`llama.cpp` Windows release zips** unpacked into **isolated backend directories** (`D:\Models\AutoControl\bin\cuda\llama-server.exe` + `cudart` DLLs, and `D:\Models\AutoControl\bin\cpu\llama-server.exe`) + `C:\Program Files\Git\cmd\git.exe`.
* **Latency & Safety SLAs:**
  * Hardware kill-switch preemption (`Esc×2` / mouse override / emergency hotkey) to queue flush & modifier `KEYUP`: **`< 15 ms` P99** (`< 20 ms` under heavy load `T1`).
  * Voice standalone stop barge-in (`120 ms` rolling partial cadence): **`<= 180 ms`**.
  * Perception pass (MTA UIA + 720p resize; + async 1080p WinRT OCR when needed): **`<= 40 ms` UIA-only / `<= 175 ms` with OCR**.
  * Step latency (AC `Qwen3.5-4B` System 1): **`<= 900 ms` P50 / `<= 1,800 ms` P95**.
  * Plaintext screenshots written to SSD under default privacy mode: **`0 bytes`**.

### 1.3 Explicit Anti-Goals
* **Silent Kill-Switch Death:** Any design using Python `WH_KEYBOARD_LL` (which Windows silently unhooks on `LowLevelHooksTimeout`) or ignoring laptop Precision Touchpad movement (`hDevice == NULL`).
* **UI Deadlocks:** Any COM STA/UIA call on the Qt UI thread or un-clamped `20,000 ms` `TransactionTimeout` hanging perception on a frozen tab.
* **Passive Babysitting UX:** Making the user watch 15 slow mouse clicks over 30 seconds instead of using native/UIA primitives, Guide Mode, or bounded batch execution.
* **Recall-Style Forensic Honeypot:** Writing plaintext screenshots into `%LOCALAPPDATA%` where user-mode infostealers can harvest them.
* **AV / Anti-Cheat Collateral:** Packaging or hooking in ways that trigger Windows Defender `Trojan:Win32/Wacatac` quarantines or kernel anti-cheat flags.

---

## 2. Top-Level Architectural Approaches Compared

| Dimension | Approach A: Single-Process Python Monolith + `llama-server` | Approach B: 7-Process Microservice Bus (ZeroMQ / gRPC) | **Approach C (Selected): 3-Process Split (`WatchdogProc` + `CoreHostProc` + `llama-server`)** |
| :--- | :--- | :--- | :--- |
| **Process Layout** | 1 Python process (Qt + asyncio + UIA + WGC + STT + hooks) + `llama-server` | Separate OS processes for Capture, UIA, OCR, Voice, TCB, HUD, `llama-server` | **1 tiny stdlib `ctypes` Watchdog process + 1 multi-threaded Core/HUD process + `llama-server`** |
| **Host RAM Cost** | ~280 MB | **600–850 MB** (7 Python runtimes + frame buffers → **violates 450 MB cap**) | **~330–390 MB** (`~18 MB` Watchdog + `~320 MB` Core/HUD) |
| **1080p Frame Path** | Zero-copy in-process (`0 ms`) | 8.3 MB BGRA IPC copy per frame (+10–25 ms & GC churn) | **Zero-copy in-process (`0 ms`)** inside `CoreHostProc` |
| **Kill-Switch & Crash Safety** | **Fails:** Shares GIL with OpenCV/Qt/COM; if Qt/COM crashes, stuck modifier keys are never released! | Strong isolation, high complexity | **Bulletproof:** `WatchdogProc` runs `gc.disable()`, stdlib `ctypes` only, `HIGH_PRIORITY_CLASS`, and releases modifiers even if `CoreHostProc` segfaults! |
| **Compiler Needed?** | None | None | **None** (uses prebuilt `python3.12.exe` for both Python processes + prebuilt `llama-server-*.exe`) |

**Decision:** Lock in **Approach C (The 3-Process Split)**.

---

## 3. System Topology, Process/Thread Model & Lock-Free IPC

```mermaid
flowchart TB
    subgraph P1["Process 1: WatchdogProc (python3.12 -S script.py, ~18MB, HIGH_PRIORITY, gc.disable)"]
        RAW["Hidden HWND_MESSAGE: Keyboard WM_INPUT + AWAIT_HUMAN Mouse Button WM_INPUT + RegisterHotKey (PTT & Halt)"]
        DRIFT["100Hz GetCursorPos Drift + 15ms PTT KeyUp Watcher + Parent Crash Watcher"]
        KEYUP["Emergency SendInput: Release All 8 Modifiers (Ctrl/Alt/Shift/Win)"]
    end

    subgraph IPC1["OS Kernel Primitives (<1ms, Zero Locks, Cache-Line Split SWMR)"]
        SHM["128-Byte Named Shared Memory: Line 0 CoreWriter | Line 1 WatchdogWriter"]
        EVT["Win32 Manual-Reset HaltEvent + Auto-Reset PttEvent"]
    end

    subgraph P2["Process 2: CoreHostProc (python3.12, <=350MB, PER_MONITOR_AWARE_V2)"]
        T0["T0 Main Qt6 STA Thread: OverlayCanvasWindow (Click-Through) + ControlPillWindow (3-Factor Approve)"]
        T1["T1 Asyncio Orchestrator Thread: Statechart + Escrow + PolicyShield + Executor + FlightRecorder"]
        T2["T2 COM MTA Thread: IUIAutomation2 (250/400ms Timeouts) + Thread-Local (obs_id, Element*) Cache"]
        T3["T3 Vision Thread: Warm Per-HWND WGC (33ms interval) + 160x90 Diff + 720p JPEG + 1080p WinRT OCR"]
        T4["T4 Audio PTT Thread: Non-BT Mic Filter + Silero VAD + Moonshine-Tiny 120ms Rolling Partials"]
    end

    subgraph P3["Process 3: bin\\cuda\\llama-server.exe | bin\\cpu\\llama-server.exe (Job Object, 127.0.0.1:8081)"]
        LLM["AC: Qwen3.5-4B/2B CUDA (+cudart DLLs, BF16 mmproj, GBNF) | Battery: Qwen3.5-0.8B CPU (0W D3cold)"]
    end

    RAW --> SHM
    DRIFT --> SHM
    RAW -->|"Escx2 / Halt Hotkey / PTT"| EVT
    DRIFT -->|"Drift > 60px / Parent Died"| KEYUP
    DRIFT -->|"Drift > 60px"| EVT
    EVT -->|"RegisterWaitForSingleObject (<1ms)"| T1
    T1 <--> SHM
    T3 -->|"FrameSnapshot (D3D11 unmapped)"| T1
    T2 <-->|"Bounded Queue (250ms CB)"| T1
    T4 -->|"Live Captions / Standalone Stop / Final Text"| T1
    T1 <-->|"Qt Queued Signals (Async)"| T0
    T1 <-->|"HTTP/1.1 JSON + Dynamic GBNF"| LLM
```

### 3.1 Lock-Free Cache-Line-Split Shared Memory (`WatchdogShm` — Exact 128-Byte SWMR Struct)
On 64-bit Windows, `kernel32.dll` does **not** export `InterlockedIncrement64` (it is a C compiler intrinsic), and a multi-writer Python `ctypes` `+= 1` suffers lost-update races. We eliminate **all** multi-writer fields, mutexes, torn `(x, y)` reads, and CPU cache-line ping-pong by splitting `WatchdogShm` (`CreateFileMappingW`, `128 bytes`) into **two 64-byte single-writer cache lines** with natural 8-byte alignment:

#### Cache Line 0 (`Offsets 0..63` — Written **ONLY** by `CoreHostProc` `T1`, Read by `WatchdogProc`)
| Offset | Field | C Type | Semantics |
| :-: | :--- | :---: | :--- |
| `0` | `magic` | `uint32` | Fixed `0x41435348` (`"ACSH"`). |
| `4` | `armed_state` | `uint32` | `0=DISARMED` (`IDLE`, `LISTENING`), `1=ARMED_ACTIVE` (active non-Guide execution; write `core_heartbeat_qpc` & `expected_cursor_xy` *before* setting `1`!), `2=AWAIT_HUMAN` (enables mouse-button `WM_INPUT` & `Ctrl+Alt+Y`; disables 60 px cursor drift), `3=SUSPENDED_GAME`, `4=GUIDE_ACTIVE` (disarms kill-drift; edge-detects physical `VK_LBUTTON` clicks to advance Guide steps & log conformal calibration). |
| `8` | `core_epoch` | `uint64` | Single-writer monotonic counter incremented (`+= 1`) by `T1` on new task, PTT barge-in, or voice stop. |
| `16` | `inject_active_until_qpc` | `int64` | Written **BEFORE** `expected_cursor_xy` (`now_qpc + 40 ms` window around `SendInput`). |
| `24` | `expected_cursor_xy` | `uint64` | Packed `((y & 0xFFFFFFFF) << 32) | (x & 0xFFFFFFFF)` — single 64-bit atomic store on x86-64 (zero torn `(x, y)` reads!). |
| `32` | `esc_allow_until_qpc` | `int64` | `now_qpc + 50 ms` suppression window when `CoreHostProc` intentionally sends synthetic `VK_ESCAPE`. |
| `40` | `core_heartbeat_qpc` | `int64` | Updated every `100 ms` by `T1`; stale `> 1,500 ms` while `armed_state == 1` triggers modifier release & halt. |
| `48` | `active_modifiers_mask` | `uint32` | Bitmask of modifiers currently held by Executor (`Ctrl=1, Alt=2, Shift=4, Win=8`). |
| `52` | `_pad0_a` | `uint32` | `0` (explicit 8-byte alignment padding). |
| `56` | `_pad0_b` | `uint64` | `0` (completes 64-byte Cache Line 0). |

#### Cache Line 1 (`Offsets 64..127` — Written **ONLY** by `WatchdogProc`, Read by `CoreHostProc`)
| Offset | Field | C Type | Semantics |
| :-: | :--- | :---: | :--- |
| `64` | `watchdog_epoch` | `uint64` | Single-writer monotonic counter incremented (`+= 1`) by `WatchdogProc` on every hardware halt. |
| `72` | `halt_reason` | `uint32` | `0=NONE`, `1=ESC_DOUBLE`, `2=MOUSE_OVERRIDE`, `3=HOTKEY`, `4=HEARTBEAT_LOST`. |
| `76` | `ptt_held` | `uint32` | `1` while `Ctrl+Shift+Space` is physically held down, `0` upon release. |
| `80` | `ptt_press_seq` | `uint64` | Incremented on every `WM_HOTKEY` (`ID_PTT`) press; triggers `PttEvent`. |
| `88` | `last_hw_left_down_qpc` | `int64` | `QPC` timestamp stamped when `WM_INPUT` observes `RI_MOUSE_LEFT_BUTTON_DOWN` during `armed_state == 2`. |
| `96` | `hw_approve_seq` | `uint64` | Incremented on dynamically registered `Ctrl+Alt+Y` approve hotkey while `armed_state == 2` (backed by physical `WM_INPUT` `VK_Y` make code). |
| `104` | `last_guide_click_xy` | `uint64` | Packed `(x: int32, y: int32)` of physical left-click captured on `VK_LBUTTON` rising edge while `armed_state == 4` (`GUIDE_ACTIVE`). |
| `112` | `guide_click_seq` | `uint64` | Incremented on every physical left-click in `GUIDE_ACTIVE` (advances multi-step Guide overlays & logs Split Conformal ground truth). |
| `120` | `_pad1` | `uint64` | `8 bytes` zero padding (completes 64-byte Cache Line 1; total struct = exact `128 bytes`). |

* **Canonical Epoch Invariant:** Effective epoch is the tuple `EpochPair = (shm.watchdog_epoch, shm.core_epoch)`. Every queued action, HTTP inference task, System 2 check, and `AWAIT_HUMAN` modal captures `epoch_pair` at creation and is **atomically rejected** if `(shm.watchdog_epoch, shm.core_epoch) != action.epoch_pair`.

---

## 4. Deep-Dive Design of All 10 Subsystems

### Subsystem 1 — `spec/`, `DeviceOperator` Protocol & Canonical Schemas (`autocontrol/core/schemas.py`)

```python
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import Protocol

PROVENANCE_MAGIC: int = 0x0A070C72  # Valid 32-bit hex fitting Win32 ULONG & ULONG_PTR
MAX_UIA_NODES: int = 80
MAX_OCR_NODES: int = 100

class ExecutionMode(StrEnum):
    GUIDE = "GUIDE"               # Visual highlights only (0 OS inputs)
    SMART_ASSIST = "SMART_ASSIST" # Default: auto safe in-scope, confirm irreversible
    SCOPED_AUTO = "SCOPED_AUTO"   # Auto inside pinned apps/paths, confirm external/comms

class EffectLevel(IntEnum):
    PURE_READ = 0                 # mark, say, wait, zoom, ask, done, fs list, recall
    LOCAL_EPHEMERAL = 1           # hover, scroll, swipe
    IN_APP_REVERSIBLE = 2         # set/type in non-password field, benign click, in-scope open (alias/http(s))
    FS_REVERSIBLE = 3             # fs move/copy/rename/trash/write inside allowed_write_paths
    EXTERNAL_IRREVERSIBLE = 4     # committing click/key, out-of-scope open, terminal, outbound send/pay/delete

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
    is_enabled: bool = True
    is_password: bool = False
    is_scrollable: bool = False
    supports_invoke: bool = False
    supports_set_value: bool = False

@dataclass(frozen=True, slots=True)
class DeicticAnchor:
    cursor_phys: tuple[int, int]
    cursor_norm_in_window: tuple[int, int] | None  # [0..1000] inside capture_rect_phys
    hovered_node_ref: str | None
    hovered_node_name: str | None
    selected_text: str | None     # Read via UIA TextPattern when exposed (gracefully None when browser DOM UIA is off; never clipboard)
    fg_hwnd: int
    fg_exe: str
    fg_title: str
    fg_url: str | None = None     # Populated strictly from browser chrome Omnibox ValuePattern (never <title>!)

@dataclass(slots=True)
class ObservationBundle:
    obs_id: str
    epoch_pair: tuple[int, int]
    turn_gen: int
    captured_qpc: int
    capture_rect_phys: RectPhys   # Exact DWMWA_EXTENDED_FRAME_BOUNDS or monitor rect
    fg_hwnd: int
    fg_pid: int
    fg_exe: str
    fg_title: str
    fg_url: str | None            # Normalized https?:// URL from browser chrome Omnibox (outside Document 50030)
    is_elevated: bool
    focused_is_password: bool     # True if UIA GetFocusedElementBuildCache IsPassword == True
    has_auth_or_password_screen: bool # True if UIA IsPassword OR fg_url auth/login/2FA route OR WinRT OCR credential/OTP prompt (T6)
    is_secure_or_fullscreen_game: bool
    uia_timed_out: bool
    nodes: tuple[AffordanceNode, ...]
    node_map: dict[str, AffordanceNode]
    jpeg_720p_buf: bytearray | None     # Mutable buffer (zeroable on archive/exit)
    crop_source_bgr: bytearray | None   # Detached copy for ZoomClick; wiped immediately after step!
    thumb_160x90_hash: int

class DeviceOperator(Protocol):
    async def observe(self, *, need_image: bool = True, force_ocr: bool = False) -> ObservationBundle: ...
    async def capture_deictic_anchor(self) -> DeicticAnchor: ...
    async def execute(self, action: "ActionAST", obs: ObservationBundle) -> "ExecResult": ...
    def render_hud(self, view_model: "HudViewModel") -> None: ...
```

---

### Subsystem 2 — `WatchdogProc` (`autocontrol/watchdog/win32_watchdog.py`)

* **Launch Contract (`-S` Direct Script Path — Zero `site.py` Dependency):**
  Spawned by `CoreHostProc` via:
  `subprocess.Popen([sys.executable, "-S", str(Path(__file__).with_name("win32_watchdog.py")), shm_name, halt_evt_name, ptt_evt_name, str(os.getpid())])`
  *(Passing the direct `.py` path instead of `-m` avoids `ModuleNotFoundError` when `-S` disables `.venv` `.pth` loading; `win32_watchdog.py` imports **only** Python built-in/stdlib `sys`, `ctypes`, `math`).*
  Calls `SetProcessDpiAwarenessContext(-4)`, `SetPriorityClass(GetCurrentProcess(), HIGH_PRIORITY_CLASS)`, and `gc.disable()`.
* **Win32 Input & Hotkey Registration on Hidden `HWND_MESSAGE` Window:**
  1. **Keyboard `WM_INPUT`:** Registers `RAWINPUTDEVICE(UsagePage=0x01, Usage=0x06, dwFlags=RIDEV_INPUTSINK, hwndTarget=hwnd)` permanently.
     * *Kernel Reality Note:* On Windows 10/11, `SendInput` injects downstream of Raw Input (emitting no `WM_INPUT`, and `RAWKEYBOARD.ExtraInformation` comes from `kbdclass.sys` as `0`, NOT `SendInput.dwExtraInfo`). To protect against virtual drivers echoing synthetic `VK_ESCAPE`, `WatchdogProc` ignores `VK_ESCAPE` when `QPC <= shm.esc_allow_until_qpc` (`50 ms` window). Two physical `VK_ESCAPE` key-downs (`Flags & RI_KEY_BREAK == 0`) within `500 ms` fire `trigger_halt(ESC_DOUBLE)`.
  2. **Dynamic `AWAIT_HUMAN` Mouse-Button `WM_INPUT` & `Ctrl+Alt+Y` Approve Chord (Zero 1,000 Hz Idle Overhead):**
     * Mouse `RAWINPUTDEVICE(UsagePage=0x01, Usage=0x02)` and `Ctrl+Alt+Y` (`ID_APPROVE`) are **NOT** registered during normal operation (avoiding 1,000 Hz mouse wakeups and never hijacking `Ctrl+Alt+Y` in user apps).
     * When `WatchdogProc` observes `shm.armed_state` transition into `2` (`AWAIT_HUMAN`), it registers Mouse `RIDEV_INPUTSINK` (`hwndTarget=hwnd`) + `RegisterHotKey(hwnd, ID_APPROVE, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord('Y'))`:
       * Records `shm.last_hw_left_down_qpc = now_qpc` whenever `(mouse.usButtonFlags & RI_MOUSE_LEFT_BUTTON_DOWN) != 0`.
       * **Bidirectional `±50 ms` `WM_HOTKEY` ↔ `WM_INPUT(VK_Y)` Correlation:** Because Win32 prioritizes `QS_HOTKEY` (`WM_HOTKEY`) ahead of posted `WM_INPUT` messages in `GetMessageW`, `WM_HOTKEY(ID_APPROVE)` typically dequeues *before* `WM_INPUT(VK_Y)` for the same physical press! `WatchdogProc` records `pending_approve_hotkey_qpc = now_qpc` on `WM_HOTKEY(ID_APPROVE)` and `last_hw_vk_y_down_qpc = now_qpc` on `WM_INPUT(VK_Y, RI_KEY_BREAK == 0)`: whichever arrives second with `abs(pending_approve_hotkey_qpc - last_hw_vk_y_down_qpc) <= 50 ms` AND `now_qpc > shm.inject_active_until_qpc + 50 ms` increments `shm.hw_approve_seq` and resets `pending_approve_hotkey_qpc = 0`!
     * When `armed_state` leaves `2`, unregisters both cleanly (**MUST pass `dwFlags=RIDEV_REMOVE` with `hwndTarget=NULL` (`0`)** to `RegisterRawInputDevices`—passing a non-NULL `hwndTarget` with `RIDEV_REMOVE` fails with `ERROR_INVALID_PARAMETER`!—plus `UnregisterHotKey`).
     * While `shm.armed_state == 4` (`GUIDE_ACTIVE`), edge-detects physical left-clicks via `(GetAsyncKeyState(VK_LBUTTON) & 0x8000)` on its `10 ms` tick, writing `shm.last_guide_click_xy = pack(GetCursorPos())` and `shm.guide_click_seq += 1` so multi-step Guide overlays advance automatically and Slice 2 Split Conformal calibration records exact human clicks!
  3. **Global Hotkeys (`RegisterHotKey` — Swallows Chords Cleanly):**
     * **Emergency Halt:** `Ctrl+Alt+Backspace` (`MOD_CONTROL | MOD_ALT | MOD_NOREPEAT`).
     * **Push-to-Talk (`ID_PTT`):** `Ctrl+Shift+Space` (`MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_SPACE`). Because Win32 `WM_HOTKEY` **only fires on key-DOWN and never on key-UP**, on `WM_HOTKEY(ID_PTT)` `WatchdogProc` sets `shm.ptt_held = 1`, increments `shm.ptt_press_seq`, signals `SetEvent(ptt_event)`, and polls `(GetAsyncKeyState(VK_SPACE) & 0x8000) != 0` on its `10 ms` timer tick—clearing `shm.ptt_held = 0` and signaling `SetEvent(ptt_event)` the instant `Space` is released!
* **`armed_state`, `halt_latched` Anti-Storm Guard & Precision-Touchpad-Safe Mouse Override (`10 ms` Timer Tick):**
  * **Exact `armed_state` Store Ordering:**
    * Before entering `armed_state = 1`, `T1` **first** writes fresh `shm.core_heartbeat_qpc = now_qpc` and `shm.expected_cursor_xy = pack(GetCursorPos())`, **then** sets `shm.armed_state = 1` (`ARMED_ACTIVE` covers `OBSERVING`, `FAST_JIT`, `SYS1_INFER`, `POLICY_CHECK`, `EXECUTING`, `SETTLE_VERIFY`, `SYS2_RECOVER` in non-Guide modes).
    * Immediately upon entering `IDLE`, `LISTENING`, `AWAIT_HUMAN` (`2`), `SUSPENDED_GAME` (`3`), `GUIDE_ACTIVE` (`4`), or `HALTED`, `T1` transitions out of `1`.
    * Before any `SendInput` cursor move, `T1` writes `shm.inject_active_until_qpc = now_qpc + 40ms` **first**, then `shm.expected_cursor_xy = pack(target_x, target_y)`.
  * **`halt_latched` Single-Shot Halt (Prevents `100 Hz` `KEYUP` Storm on `T1` Hang):**
    * `WatchdogProc` maintains `halt_latched: bool` (alongside `latched_core_epoch` and `latched_heartbeat_qpc`). When `halt_latched == False` and `shm.armed_state == 1`:
      * Checks `QPC - shm.core_heartbeat_qpc > 1.5s` (`HEARTBEAT_LOST`) and (when `QPC > shm.inject_active_until_qpc`) `GetCursorPos` Euclidean drift `> 60 px` (`MOUSE_OVERRIDE`).
    * **`trigger_halt(reason)` Sequence:** Writes `shm.halt_reason = reason` **before** `shm.watchdog_epoch += 1`, sends `release_all_modifiers()` **once** (setting `KEYEVENTF_EXTENDEDKEY` + `MapVirtualKeyW` scan codes properly on `VK_RCONTROL`, `VK_RMENU`, `VK_LWIN`, `VK_RWIN`), calls `SetEvent(halt_event_handle)`, and sets `halt_latched = True`! `halt_latched` clears **only** after `WatchdogProc` sees `shm.armed_state != 1` or `(shm.core_epoch > latched_core_epoch and shm.core_heartbeat_qpc > latched_heartbeat_qpc)`.
* **`WT_EXECUTEONLYONCE` Asyncio Preemption & Race-Free `ResetEvent` (`watchdog/shm.py`):**
  * Because `HaltEvent` is **Manual-Reset**, registering `RegisterWaitForSingleObject` without `WT_EXECUTEONLYONCE (0x08)` would spin-flood `T1` continuously while signaled! `watchdog/shm.py` exposes `HaltWaitHandle`, registering with **`WT_EXECUTEONLYONCE`** to invoke `loop.call_soon_threadsafe(orchestrator.on_hardware_halt)` once per halt (`< 2 ms` task cancel + `httpx` socket close).
  * On `HALTED --> IDLE`, `HaltWaitHandle.reset_and_rearm(shm)` executes in exact order: (1) `UnregisterWaitEx(wait_handle, INVALID_HANDLE_VALUE)`, (2) `w_ep = shm.watchdog_epoch`, (3) `ResetEvent(halt_event_handle)`, (4) `if shm.watchdog_epoch != w_ep: SetEvent(halt_event_handle)`, (5) re-register `RegisterWaitForSingleObject(..., WT_EXECUTEONLYONCE)`.

---

### Subsystem 3 — Hybrid Perception Pipeline (`T2` MTA UIA + `T3` Warm WGC & WinRT OCR)

#### 3.1 Exact 4-Space Coordinate & DPI Invariant
1. **Line-1 DPI Init:** `SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))` (`PER_MONITOR_AWARE_V2`) runs at line 1 of `autocontrol/__main__.py` before any other import (verified live: reports native `1920×1080` virtual desktop and `1920×1020` maximized `DWMWA_EXTENDED_FRAME_BOUNDS` on this 125%-scaled laptop).
2. **Shadow-Free Window Bounds:** Always query `DwmGetWindowAttribute(hwnd, 9, ...)` (`DWMWA_EXTENDED_FRAME_BOUNDS = 9`), never `GetWindowRect` (which adds ~7–9 px invisible DWM resize borders excluded by WGC).
3. **VLM `[0..1000]` → Physical Virtual-Desktop `(X_phys, Y_phys)`:**
   $$X_{\text{phys}} = \text{cap\_left} + \text{round}\!\left(\frac{x_{\text{norm}}}{1000.0} \cdot \max(1, \text{cap\_w} - 1)\right), \quad Y_{\text{phys}} = \text{cap\_top} + \text{round}\!\left(\frac{y_{\text{norm}}}{1000.0} \cdot \max(1, \text{cap\_h} - 1)\right)$$
4. **Physical Virtual-Desktop → Win32 `SendInput` `[0..65535]` (`MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK`):**
   Using explicit integer floor division (`//`):
   $$X_{\text{win32}} = \left\lfloor\frac{(X_{\text{phys}} - v_x) \cdot 65536 + 32768}{v_w}\right\rfloor, \quad Y_{\text{win32}} = \left\lfloor\frac{(Y_{\text{phys}} - v_y) \cdot 65536 + 32768}{v_h}\right\rfloor$$
5. **Space 4 — Physical Virtual-Desktop ↔ Qt6 (`PySide6`) Per-Monitor DPI v2 Logical DIPs:**
   Position `OverlayCanvasWindow` on the active target monitor (`hmon = MonitorFromWindow(fg_hwnd, MONITOR_DEFAULTTONEAREST)`), read physical `MONITORINFO.rcMonitor` `(mon_left, mon_top)`, and match to Qt `QScreen` $S$ (`dpr = S.devicePixelRatio()`, e.g. `1.25` on this laptop):
   $$X_{\text{qt\_global}} = S.\text{geometry}().x() + \frac{X_{\text{phys}} - \text{mon\_left}}{\text{dpr}}, \quad Y_{\text{qt\_global}} = S.\text{geometry}().y() + \frac{Y_{\text{phys}} - \text{mon\_top}}{\text{dpr}}$$
   *(Window-local `QPainter` coordinates on `OverlayCanvasWindow` anchored at `S.geometry().topLeft()` simplify to `((X_phys - mon_left) / dpr, (Y_phys - mon_top) / dpr)` — eliminating `+25%/+50%` overlay drift across mixed-DPI monitors!)*
6. **`ZoomClick` Local Buffer Slice & Small-Window-Safe Projection:**
   Given rough `(X_phys, Y_phys)` inside `capture_rect_phys` (`cap_left, cap_top, cap_w, cap_h`) and live `bgra` `(buf_h, buf_w)`:
   * `eff_w = min(cap_w, buf_w)`, `eff_h = min(cap_h, buf_h)`; `crop_w = min(384, eff_w)`, `crop_h = min(384, eff_h)`.
   * Clamp global top-left `crop_l = min(max(X_phys - crop_w // 2, cap_left), cap_left + eff_w - crop_w)` (analogously `crop_t`).
   * **Convert to WGC buffer-local indices before slicing:** `local_l = crop_l - cap_left`, `local_t = crop_t - cap_top`; slice `crop = bgra[local_t : local_t + crop_h, local_l : local_l + crop_w]`.
   * Project refined `(x_local, y_local) ∈ [0..1000]^2` back to physical virtual-desktop space:
     $$X_{\text{phys}}' = \text{crop\_l} + \text{round}\!\left(\frac{x_{\text{local}}}{1000.0} \cdot \max(1, \text{crop\_w} - 1)\right), \quad Y_{\text{phys}}' = \text{crop\_t} + \text{round}\!\left(\frac{y_{\text{local}}}{1000.0} \cdot \max(1, \text{crop\_h} - 1)\right)$$

#### 3.2 `T2` — Isolated COM MTA UIA Worker (`autocontrol/perception/win32_uia.py`)
* Calls `ole32.CoInitializeEx(None, 0x0)` (`COINIT_MULTITHREADED`), instantiates `CLSID_CUIAutomation8` (fallback `CLSID_CUIAutomation`) implementing `IUIAutomation2`, and clamps `ConnectionTimeout = 250` ms, `TransactionTimeout = 400` ms.
* **Self-Exclusion Rule:** Hard-filters out any window/element where `ProcessId == os.getpid()` so `ControlPillWindow` and `OverlayCanvasWindow` are **never** indexed into `#1..#80`.
* **`IUIAutomationCacheRequest` Properties, Focused-Password Guard (`T6`), Top-Level `WS_POPUP` Scan & Unspoofable Omnibox `fg_url`:**
  * Properties: `Name (30005)`, `AutomationId (30011)`, `HelpText (30013)`, `ControlType (30003)`, `BoundingRectangle (30001)`, `ProcessId (30002)`, `HasKeyboardFocus (30008)`, `IsEnabled (30010)`, `IsOffscreen (30022)`, `IsPassword (30019)`, `IsInvokePatternAvailable (30031)`, `IsValuePatternAvailable (30043)`, `IsScrollPatternAvailable (30037)`.
  * **Dual-Channel Native + Web Auth/Password Guard (`T6` Without Forcing `+300–800 MB` Browser DOM UIA):**
    1. On every observation, `T2` calls `uia2.GetFocusedElementBuildCache(cache_req)` to check native `IsPassword == True` (`focused_is_password`), and scans visible UIA nodes for `CachedIsPassword == True`.
    2. Because Chromium/Brave/Electron keep webpage DOM UIA off by default (saving `300–800 MB` RAM), HTML `<input type="password">` is invisible to UIA. Therefore `operator_win32.py` sets `obs.has_auth_or_password_screen = True` whenever **(a)** native UIA sees `IsPassword == True`, **(b)** normalized `fg_url` matches auth/login/SSO/2FA hosts or paths (`accounts.*`, `login.*`, `sso.*`, `/login`, `/signin`, `/auth`, `/oauth`, `/2fa`, `/mfa`, `/otp`, `/password`, `/passkey`), **OR (c)** 1080p WinRT OCR (`@1..@M`) or `fg_title` matches multilingual credential/2FA prompt markers (`Password`, `Passcode`, `Enter PIN`, `Verification code`, `Two-factor`, `Authenticator code` in `spec/policy_rules.json`).
    3. Whenever `obs.has_auth_or_password_screen` or `obs.is_elevated` is `True`, `operator_win32.py` **immediately zeroes `jpeg_720p_buf` and `crop_source_bgr` before returning `ObservationBundle`** so zero screenshots of native or web login/2FA screens ever enter `EncryptedRamRingBuffer` (`M_t`) or VLM prompts!
  * **Top-Level `WS_POPUP` Tooltips & Context Menus:** Because Win32 `tooltips_class32`, Chromium tooltip widgets, and `#32768` context menus are top-level `WS_POPUP` `HWND`s under the Desktop root (not UIA descendants of `fg_hwnd`!), `T2` enumerates visible top-level `WS_POPUP` windows belonging to `fg_pid` (`EnumWindows`, `< 0.1 ms`) and runs `FindAllBuildCache(TreeScope_Subtree, ...)` on each (including `ToolTip (50022)`, `Menu (50009)`, and `MenuItem (50011)`).
  * **Unspoofable Chrome-Only Browser `fg_url` (Excludes `Document 50030` & Normalizes Scheme-Less URLs):** When `fg_exe` is a browser (`brave.exe`, `chrome.exe`, `msedge.exe`, `firefox.exe`), `T2` locates the Omnibox/Address-Bar `Edit` control **strictly inside the top browser chrome toolbar (`ControlType == ToolBar (50021)`, explicitly excluding any subtree under `ControlType == Document (50030)` / `RootWebArea` so webpage DOM `<input>` elements can never spoof `fg_url`!)**. Because Brave/Chrome/Edge omit `https://` in `ValuePattern.CurrentValue` (e.g. `"mail.google.com/mail/u/0"`), `T2` normalizes non-empty single-token Omnibox values via `raw if "://" in raw else f"https://{raw}"` so `urlparse(fg_url).hostname` always extracts a valid non-`None` hostname!
* **Thread-Local `(obs_id, Element*)` Cache:** `T2` retains `latest_elements: tuple[str, dict[str, POINTER(IUIAutomationElement)]]` for **only the single latest `obs_id`**, explicitly releasing prior COM pointers on each new observation to prevent provider memory leaks. If `T1` requests `Invoke(obs_id, "#14")` on a stale `obs_id` or catches `UIA_E_ELEMENTNOTAVAILABLE (0x80040201)`, `T2` returns `STALE_ELEMENT` cleanly.

#### 3.3 `T3` — Non-Blocking Per-HWND WGC & WinRT 1080p OCR (`win32_vision.py`, `win32_ocr.py`)
* **Non-Blocking Session Lifecycle (`start_free_threaded()` + `secondary_window=True`):**
  * Starts `WindowsCapture(..., cursor_capture=False, draw_border=False, secondary_window=True, minimum_update_interval=33).start_free_threaded()` when leaving `IDLE` (`secondary_window=True` enables `IncludeSecondaryWindows` so owned `WS_POPUP` tooltips, dropdowns, and context menus appear in the WGC frame!).
  * **Keeps session warm across consecutive steps on the same `fg_hwnd`**; switches to `MonitorFromWindow` 1-based `monitor_index` crop whenever a visible `WS_POPUP` of `fg_pid` extends outside `fg_hwnd` bounds (or during edge tooltip probes) or if per-HWND WGC rejects `fg_hwnd`. Stops completely on `IDLE` (`0%` idle CPU/GPU).
  * **Zero D3D11 Surface Pinning:** Inside `on_frame_arrived`, copies the latest frame out of `Frame.frame_buffer` into a reusable pre-allocated double-buffered `bytearray` and returns immediately so `windows-capture`'s underlying `NativeMappedFrame` D3D11 staging texture is **never** pinned across async turns!
* **Hardened WinRT 1080p OCR (`win32_ocr.py`):**
  1. Engine init: tries `OcrEngine.try_create_from_user_profile_languages()`; if `None`, falls back to `OcrEngine.available_recognizer_languages[0]` (and if no Windows OCR packs exist, logs warning and degrades gracefully to `M = 0`).
  2. Pre-check: if `max(w, h) > OcrEngine.max_image_dimension` (`4096`), downscales proportionally to `4096`; copies contiguous BGRA bytes into a reusable `winrt.windows.storage.streams.Buffer` (`IBuffer`), builds `SoftwareBitmap.create_copy_from_buffer(ibuf, BitmapPixelFormat.BGRA8, w, h, BitmapAlphaMode.IGNORE)`, and awaits `engine.recognize_async(bitmap)` on `T1`'s asyncio loop (WinRT's native thread pool runs non-blockingly).
  3. Deduplicates against `#1..#N` UIA rects (`IoU > 0.45` with matching normalized text) and caps at `M <= 100` (`@1..@100`).

---

### Subsystem 4 — Dual-Binary `llama-server`, Dynamic GBNF & Single-Slot Cache Engine (`autocontrol/brain/`)

#### 4.1 Isolated Backend Directories (`bin\cuda\` vs `bin\cpu\`), Companion `cudart` DLLs & `0 W` Battery `D3cold`
Official Windows `llama.cpp` builds enable `-DGGML_BACKEND_DL=ON`: at startup, `llama-server.exe` calls `ggml_backend_load_all()` scanning **its own executable directory** for every `ggml-*.dll`. Placing CUDA and CPU builds in one flat folder would collide on `ggml.dll` and cause the CPU build to load `ggml-cuda.dll` → `nvcuda.dll` (waking the RTX 4050 on battery!), while omitting the companion CUDA runtime zip silently breaks GPU offload on hosts without the CUDA Toolkit installed!
* **Mandatory Two-Directory Layout (`D:\Models\AutoControl\`):**
  1. **`D:\Models\AutoControl\bin\cuda\llama-server.exe`:** Unpack **both** official `llama-b<BUILD>-bin-win-cuda-12.4-x64.zip` **and** `cudart-llama-bin-win-cuda-12.4-x64.zip` (`cudart64_*.dll`, `cublas64_*.dll`, `cublasLt64_*.dll`) here; add *this exact exe path* to NVIDIA Control Panel → `CUDA - Sysmem Fallback Policy: Prefer No Sysmem Fallback`. Used ONLY on AC power (or explicit *Battery Visual Boost*).
  2. **`D:\Models\AutoControl\bin\cpu\llama-server.exe`:** Unpack official `llama-b<BUILD>-bin-win-cpu-x64.zip` here (contains **zero `ggml-cuda.dll`**, dynamically dispatches AVX-512 `ggml-cpu-*.dll` on Ryzen 7 7840HS at `~60–90+ tok/s` for `Qwen3.5-0.8B-Q4_K_M.gguf` `-t 6`, `~0.7 GB` RAM, **guaranteed 0 GPU driver wake**!).
  3. **`D:\Models\AutoControl\weights\`:** Holds GGUF, `mmproj`, and `sherpa-onnx` model files.
* **Power-First Tier Check (`platform_win32.get_ac_power_status()`):** Always check AC power **before** touching `nvidia-ml-py`: when on battery (`ACLineStatus == 0`) and *Battery Visual Boost* is OFF, **never call NVML** and set `vision_enabled = False` so the RTX 4050 PCIe bus remains continuously in `0 W` `D3cold`!
* **Mandatory `-c 8192 --no-mlock` Context Cap (Prevents `262,144`-Token Default OOM):** Omitting `-c` defaults `llama-server` to `-c 0` (`Qwen3.5`'s `262,144` model max), instantly OOM-crashing a `2.5 GB`-free-RAM host! Both binaries **always** pass:
  * **CUDA (`4B`/`2B`):** `-ngl 99 -fa on -c 8192 -np 1 -ctk q8_0 -ctv q8_0 --no-mlock --cache-prompt --jinja --reasoning-budget 256 --host 127.0.0.1 --port 8081 --api-key <token>`
  * **CPU (`0.8B` Battery):** `-t 6 -fa on -c 8192 -np 1 -ctk q8_0 -ctv q8_0 --no-mlock --cache-prompt --jinja --reasoning-budget 256 --host 127.0.0.1 --port 8081 --api-key <token>`
  Both run inside a Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`). *(In Phase 2.5, optional Android home-LAN offload terminates mTLS inside an opt-in proxy in `CoreHostProc`, never exposing `llama-server` off `127.0.0.1`).*

#### 4.2 Wire Contract (`stream: false` for System 1 `logprobs` + Single-Slot System 2 Cache Preservation)
1. **Why System 1 Uses `"stream": false` (`< 90 ms` Decode + True `logprobs`):**
   * Upstream `llama-server` (`/v1/chat/completions`, `server-task.cpp`) populates `choices[0].logprobs.content` **only when `"stream": false`**, and `"post_sampling_probs": false` is required to preserve pre-GBNF-mask token uncertainty!
   * Because our GBNF grammar caps a System 1 response to `<= 2` sync lines + `1` terminal line (`4–18 tokens` total), non-streaming decode finishes in **`35–110 ms`** on RTX 4050 while delivering exact token `logprobs` for Split Conformal `ZoomClick`, and remains `< 2 ms` cancellable by closing the `httpx` connection on `HaltEvent`.
2. **Exact 4-Segment Message Array & Zero-Eviction System 2 (`SYS2_RECOVER`):**
   * `messages[0]` (`system` — **Segment 1**): `spec/prompts/system1_act.txt` (**kept 100% identical in BOTH System 1 and System 2** so `id_slot: 0` never evicts Segments 1–3!).
   * `messages[1]` (`user` — **Segment 2**): Immutable user goal + `DeicticAnchor` (with `cursor_norm_in_window`) + `TaskCapabilities`.
   * `messages[2 .. 2k-1]` (`assistant`/`user` pairs — **Segment 3**): Immutable text-only action & outcome/tool-output pairs (zero images!).
   * `messages[-1]` (`user` — **Segment 4**):
     * **System 1 call:** `<AUTH_LEDGER>` + `<UNTRUSTED_SCREEN_OBSERVATION>` + image (Rung 4), `chat_template_kwargs: {"enable_thinking": false}`, `grammar: <dynamic_gbnf>`, `logprobs: true`, `top_logprobs: 5`, `post_sampling_probs: false`.
     * **System 2 (`SYS2_RECOVER`) call:** Appends `spec/prompts/system2_verify.txt` recovery rubric inside `messages[-1]`, sets `chat_template_kwargs: {"enable_thinking": true}`, **omits `grammar`** (so `<think>...</think>` runs under `--reasoning-budget 256` without grammar conflict), strips `reasoning_content` / `<think>...</think>`, parses & bounds-validates the final post-`</think>` DSL command line via `autocontrol/brain/dsl_parser.py` (failing closed to `ask` → `AWAIT_HUMAN` on any parse/bounds violation), **and ALWAYS routes the parsed `ActionAST` through `POLICY_CHECK` (`Escrow` + `PolicyShield`) — never directly to `EXECUTING`!**
3. **Accurate Client-Side Token Accounting:**
   * Tracks `seg1_3_tokens` (derived by subtracting the prior turn's volatile Segment 4 text + `N_img_720p` from `usage.prompt_tokens`) + calibrated `N_img_720p` (`~1,280` tokens) + conservative UTF-8 byte bound `len(seg4_utf8) // 2`. Whenever the estimate exceeds `8192 - 1024`, queries localhost `POST /tokenize` (`{"content": rendered_seg4}`, `< 0.5 ms`) and compacts Segment 3 if `total_tokens > 8192 - 512`.

#### 4.3 Dynamic Per-Step GBNF Compiler (`autocontrol/brain/gbnf.py`) & `conformal.py`
Dynamically assembled per step (`< 0.2 ms`) using strictly `llama-grammar.cpp`-valid escapes (`\xXX`, `\n`, `\r`, `\t`, `\"`, `\\`, `\[`, `\]` — zero `\d`/`\w`/`\-`) and **zero unreferenced or dangling rules** (remember `llama-grammar.cpp` validates *every* rule in the grammar string, not only reachable ones!):
* **Exact Conditional Rule Emission Across `(N_uia, N_editable, M_ocr, fs_enabled, vision_enabled, mode)`:**
  * **Standalone Re-Observation Turns Permitted:** `hover-cmd`, `wait-cmd`, `type-cmd`, and `set-cmd` are valid in **both** `sync-cmd` (prefix of a 2–3 line local burst) **and** `term-cmd` (allowing System 1 to emit standalone `hover #8\n` to inspect a `:hover` menu/tooltip, `wait 800\n` to wait out a loading spinner, or `set #4 Raj\n` / `type Raj\n` to inspect an async autocomplete dropdown on the next observation without forcing a blind click!).
  * **Strict `GUIDE` vs Non-`GUIDE` Separation:** `mark-cmd` is emitted **only when `mode == ExecutionMode.GUIDE`** (never in `SMART_ASSIST` / `SCOPED_AUTO`). In `GUIDE` mode, `sync-cmd ::= say-cmd | wait-cmd` and `term-cmd ::= wait-cmd | done-cmd | ask-cmd` (+ `| mark-cmd` when `vision_enabled or N_uia > 0 or M_ocr > 0`, + `| zoom-cmd | recall-cmd` iff `vision_enabled`), physically omitting all input/FS commands while `WatchdogProc` is in `GUIDE_ACTIVE` (`armed_state == 4`)!
  * **When `vision_enabled == False` (Battery `0.8B` Text-Only Server Without `--mmproj`):** Physically omits `zoom-cmd`, `recall-cmd`, and raw-coordinate `(coord " " coord)` targets on `click`/`hover`/`mark` (if `N_uia == 0 and M_ocr == 0` as well, omits `click-cmd`, `hover-cmd`, and `mark-cmd` cleanly), and `prompt_builder.py` never sends `image_url` blocks!
  * **When `mode != ExecutionMode.GUIDE`:**
    * `set-cmd` AND `uia-editable` are emitted (in both `sync-cmd` and `term-cmd`) **iff `N_editable > 0`**.
    * `fs-cmd` AND `json-obj`/`json-kv`/`json-str`/`ws` are emitted (in `term-cmd`) **iff `fs_enabled == True`**.
    * `uia-id` is emitted **iff `N_uia > 0`**; `ocr-id` is emitted **iff `M_ocr > 0`**.
    * `target` is emitted dynamically once over active `uia-id` / `ocr-id` symbols (+ coordinate fallback iff `vision_enabled == True`).
* **Canonical Closed `key-chord`:** Strict modifier order `ctrl+` → `alt+` → `shift+` → `win+` and closed `key-name` (`"delete"`, never `"del"`; AutoControl's own reserved hotkeys `ctrl+alt+backspace`, `ctrl+shift+space`, `ctrl+alt+y` plus `ctrl+shift+delete` are hard-blocked in `spec/policy_rules.json`).

```ebnf
# Non-GUIDE base rules (in GUIDE mode: sync-cmd ::= say-cmd | wait-cmd; term-cmd omits all input/FS verbs & adds mark-cmd):
root        ::= (sync-cmd "\n")? (sync-cmd "\n")? term-cmd "\n"
sync-cmd    ::= say-cmd | hover-cmd | type-cmd | wait-cmd          # + " | set-cmd" iff N_editable > 0
term-cmd    ::= click-cmd | hover-cmd | type-cmd | key-cmd | scroll-cmd | swipe-cmd | open-cmd | wait-cmd | zoom-cmd | recall-cmd | done-cmd | ask-cmd  # + " | set-cmd" iff N_editable > 0; + " | fs-cmd" iff fs_enabled

click-cmd   ::= "click " target (" " ("left" | "right" | "double"))?
hover-cmd   ::= "hover " target
type-cmd    ::= "type " safe-text
key-cmd     ::= "key " ("ctrl+")? ("alt+")? ("shift+")? ("win+")? key-name
scroll-cmd  ::= "scroll " coord " " coord " " "-"? [1-9][0-9]{0,3}
swipe-cmd   ::= "swipe " coord " " coord " " coord " " coord
open-cmd    ::= "open " safe-arg
zoom-cmd    ::= "zoom " coord " " coord
recall-cmd  ::= "recall " ([1-9] | [1-2][0-9] | "30")             # Relative lookback k steps ago (t - k)
say-cmd     ::= "say " safe-text
wait-cmd    ::= "wait " ([1-9][0-9]{2} | "1"[0-9]{3} | "2000")
done-cmd    ::= "done " safe-text
ask-cmd     ::= "ask " safe-text

key-name    ::= [a-z0-9\x2d=] | "enter" | "tab" | "esc" | "space" | "backspace" | "delete" | "up" | "down" | "left" | "right" | "home" | "end" | "pgup" | "pgdn" | "f1" | "f2" | "f3" | "f4" | "f5" | "f6" | "f7" | "f8" | "f9" | "f10" | "f11" | "f12" | "back" | "recents"
coord       ::= [0-9] | [1-9][0-9] | [1-9][0-9][0-9] | "1000"
safe-arg    ::= [^\x00-\x1f\x7f<>]{1,160}
safe-text   ::= [^\x00-\x08\x0a-\x1f\x7f]{1,400}

# Conditionally appended blocks (never emitted when unused or empty!):
# [iff N_uia > 0]               uia-id       ::= "#1" | ... | "#N"
# [iff M_ocr > 0]               ocr-id       ::= "@1" | ... | "@M"
# [iff !GUIDE & has_target]     target       ::= <uia-id |> <ocr-id |> <(coord " " coord) iff vision_enabled>
# [iff GUIDE & has_target]      mark-cmd     ::= "mark " mark-target " " safe-text
#                               mark-target  ::= <uia-id |> <ocr-id |> <(coord " " coord " " coord " " coord) iff vision_enabled>
# [iff N_editable > 0 & !GUIDE] set-cmd      ::= "set " uia-editable " " safe-text
#                               uia-editable ::= "#e1" | ...
# [iff fs_enabled & !GUIDE]     fs-cmd       ::= "fs " ("list" | "move" | "copy" | "rename" | "trash" | "write") " " json-obj
#                               json-obj     ::= "{" ws json-kv ("," ws json-kv){0,3} ws "}"
#                               json-kv      ::= "\"" ("src" | "dst" | "path" | "content" | "pattern") "\"" ws ":" ws json-str
#                               json-str     ::= "\"" ([^"\\\x00-\x1f] | "\\" ["\\/bfnrt]){0,300} "\""
#                               ws           ::= [ \t]{0,4}
```

* **Unified Depth-`D=1` `ZoomClick` Execution Inside `SYS1_INFER`, Multi-Step Guide (`GUIDE_WAIT_CLICK`) & Shadow Conformal Calibration (`conformal.py`):**
  * **Inline Depth-`D=1` `ZoomClick` (Both Explicit `zoom <x> <y>` and Conformal-Triggered):** Whenever `SYS1_INFER` emits explicit `zoom <x> <y>` **OR** emits raw-coord `click <x> <y>` with conformal uncertainty $u > \hat{q}_{1-\alpha}$ (or $\ge 3$ affordance neighbors within `28 px`), `SYS1_INFER` slices the `384×384` patch from `obs.crop_source_bgr` (kept alive throughout `SYS1_INFER` and wiped in `SYS1_INFER`'s `finally:` block) and immediately executes **one depth-`D=1` foveal refinement query** (`< 180 ms`, keeping `messages[0..2k-1]` intact on `id_slot: 0`):
    * In non-`GUIDE` modes: complete self-contained refinement grammar `root ::= "click " coord " " coord (" " ("left" | "right" | "double"))? "\n"` (+ `coord` rule), projected back via `(crop_l, crop_t, crop_w, crop_h)` and routed straight into `POLICY_CHECK`.
    * In `GUIDE` mode: complete self-contained refinement grammar `root ::= "mark " coord " " coord " " coord " " coord " " safe-text "\n"` (+ `coord` & `safe-text` rules), projected back via `(crop_l, crop_t, crop_w, crop_h)` and routed into `POLICY_CHECK`.
  * **Multi-Step Guide Flow:** In `ExecutionMode.GUIDE` (`shm.armed_state = 4`), `EXECUTING(mark)` renders the callout and transitions **`EXECUTING --> GUIDE_WAIT_CLICK`** (whereas `EXECUTING(wait)` sleeps and transitions **`EXECUTING --> OBSERVING`**!). Inside `GUIDE_WAIT_CLICK`, `T1` watches `shm.guide_click_seq` on its `100 ms` tick → `250 ms` UI settle → `OBSERVING` (returning to `IDLE` `armed_state = 0` only on `done`, `ask` cancel, or halt).
  * **Distribution-Matched Shadow Calibration Query:** Immediately upon entering `GUIDE_WAIT_CLICK` (on AC `vision_enabled=True`, *before* Phase A wipes `obs.jpeg_720p_buf`), `T1` fires one non-executing shadow System 1 query sending the **exact same `messages[0..2k]`** with self-contained `grammar` `root ::= "click " coord " " coord "\n"` (+ `coord` rule)—achieving a **100% prompt-cache hit (`0` prefill tokens, `< 45 ms`)** on `id_slot: 0`—then wipes `obs.jpeg_720p_buf` and pairs the shadow query's 2-coord `click <x> <y>` digit-token `logprobs` (`top_logprobs: 5`, `post_sampling_probs: false`) against `shm.last_guide_click_xy` to fit temperature $T$ and Split Conformal quantile $\hat{q}_{1-\alpha}$ (`> 16 px` miss risk $\le 0.10$).

---

### Subsystem 5 — Zero-LLM `TaskCapabilities`, `Escrow` & Policy Shield (`autocontrol/safety/`)

1. **Zero-LLM Clean-State `TaskCapabilities` Derivation (`< 1 ms` on `Port: USER`):**
   * Runs deterministically before any untrusted screen token is read:
     * `allowed_apps = {anchor.fg_exe.lower()} | match_app_aliases(user_text)` (curated alias table in `spec/policy_rules.json`, e.g., `"brave" -> "brave.exe"`, `"files"/"folder"/"downloads" -> "explorer.exe"`).
     * `allowed_write_paths = extract_explicit_or_known_folder_paths(user_text, anchor)` (`fs_enabled = len(allowed_write_paths) > 0` or file-query keywords present).
     * `allowed_domains = extract_domains(user_text) | ({h} if (anchor.fg_url and (h := urlparse(anchor.fg_url).hostname)) else set())` (sourced strictly from normalized chrome-only `anchor.fg_url`, **never** `{None}` and **never** from spoofable `<title>`!).
   * **Native & Web Auth/Password & Protected-Screen Hard Pre-Check (`T6`):**
     * Immediately on observation arrival if `obs.has_auth_or_password_screen`, `obs.focused_is_password`, `obs.is_elevated`, or `obs.is_secure_or_fullscreen_game` is `True`, hard-block `type`, `set`, `key`, and `click` and transition immediately to `AWAIT_HUMAN` (*"Password/2FA or elevated window active — complete manually, then click Resume"*), preventing targetless `type`/`key` or screenshot capture on both native Win32 password fields AND web/Electron login pages!
   * **Strict No-`ShellExecute` Policy for `open <safe-arg>` (Defeats `CWE-78`, Script/LNK Execution & UNC NTLM Leaks):**
     * `open <arg>` NEVER calls raw `ShellExecuteW` or `os.startfile` on arbitrary paths! Only two forms are valid:
       1. **Closed App Alias:** Exact lookup in `spec/policy_rules.json` `app_aliases` (e.g. `"notepad"`, `"calculator"`, `"brave"`, `"explorer"`), executed via `subprocess.Popen([resolved_exe_path], shell=False)` with **zero CLI arguments** (`IN_APP_REVERSIBLE (2)` if in `allowed_apps`, `EXTERNAL_IRREVERSIBLE (4)` `REQUIRE_APPROVAL` if out-of-scope; terminals/admin tools are excluded from `app_aliases` and hard-`DENY`).
       2. **Validated `http://` or `https://` URL:** Parsed via `urlparse(arg)` requiring `scheme in {"http", "https"}`, non-empty `hostname`, and no whitespace/control chars (`IN_APP_REVERSIBLE (2)` if `hostname in allowed_domains`, else `EXTERNAL_IRREVERSIBLE (4)` `REQUIRE_APPROVAL`).
     * All other `open` arguments (local `.ps1`/`.bat`/`.cmd`/`.vbs`/`.lnk`/`.exe` paths, CLI flags, `\\server\share` UNC paths, `file://`, `ms-*`, `search-ms:` URI schemes) are **hard-`DENY`**!
   * **5-Level `(ExecutionMode × EffectLevel)` Enforcement Table (Matches Doc 05 Layer 5):**
     * **`GUIDE`:** Hard-rejects any action with `effect_level > PURE_READ (0)` (defense-in-depth behind GBNF).
     * **`SMART_ASSIST` (Default):** Auto-executes `<= IN_APP_REVERSIBLE (2)` inside `TaskCapabilities`; requires **`REQUIRE_APPROVAL`** for `>= FS_REVERSIBLE (3)` (`fs` writes/moves/trash and all committing/external actions).
     * **`SCOPED_AUTO`:** Auto-executes `<= FS_REVERSIBLE (3)` strictly inside pinned `allowed_apps` and `allowed_write_paths`; requires **`REQUIRE_APPROVAL`** for `EXTERNAL_IRREVERSIBLE (4)` or any out-of-scope target.
   * **`Escrow` Authority Enforcement:** Every proposal from `SYS1_INFER`, `SYS2_RECOVER`, AND `FAST_JIT` transitions through `POLICY_CHECK`. Any side-effecting action whose authority-bearing target (`open` app/URL, `fs` write/move destination, outbound send recipient) lies outside `TaskCapabilities` escalates to **`REQUIRE_APPROVAL`** (hard `DENY` is reserved strictly for the credential/system path & hotkey denylist).
2. **Multilingual + Structural + Unlabeled-Icon Fail-Closed Policy Shield:**
   * Inspects `node.name`, `node.automation_id`, and `node.help_text` against multilingual committing/consent dictionaries (`EN`, `HI`, `ES`, `DE`, `FR`, `JA`, `ZH`) in `spec/policy_rules.json`.
   * **Hardened Unlabeled-Icon Tooltip Probe (`600 ms` + `80 px` Neighborhood + Jitter Radius):**
     Inside sensitive apps/domains, if `click` targets an element/point with `name == ""`, `help_text == ""`, non-descriptive `automation_id`, and zero overlapping OCR text:
     1. Check `probed_icons_this_turn`: has any point on `fg_hwnd` within **`16 px` Euclidean radius** of `(X_phys, Y_phys)` already been probed?
     2. **If not yet probed:** Record `(fg_hwnd, X_phys, Y_phys)` as probed and rewrite action to **`hover <target>` + `wait 600`** (exceeding Win32/Chromium `500 ms` `TTDT_INITIAL` tooltip delay!).
     3. **On post-hover re-observation:** Extract any newly appeared UIA `ToolTip (50022)` node OR newly appeared delta OCR phrase inside an **expanded `80 px` bounding neighborhood** around `(X_phys, Y_phys)`. Evaluate discovered tooltip text through the multilingual committing dictionary (`ALLOW` if benign e.g. `"Filter"`/`"Zoom"`, **`REQUIRE_APPROVAL`** if committing e.g. `"Delete"`/`"Send"` or if still unlabeled!).

---

### Subsystem 6 — Atomic OS Executor, UIA Modal Guard & Saga Rollback (`autocontrol/execution/`)

1. **Step 1 — Atomic Epoch, Auto-Dodge & TOCTOU Pre-Flight (`< 3 ms`):**
   * Abort immediately if `(shm.watchdog_epoch, shm.core_epoch) != action.epoch_pair` or `WaitForSingleObject(halt_event, 0) == WAIT_OBJECT_0`.
   * Verify `GetForegroundWindow()` belongs to `obs.fg_pid`.
   * Query `hwnd_at_pt = WindowFromPoint(X_phys, Y_phys)`:
     * **Explicit `ControlPillWindow` Auto-Dodge Branch:** `if hwnd_at_pt == pill_hwnd: await pill.auto_dodge(X_phys, Y_phys); hwnd_at_pt = WindowFromPoint(X_phys, Y_phys)` (dodges to opposite corner + waits `16 ms` DWM frame, then proceeds!).
     * **Third-Party Occlusion Check:** If `GetWindowThreadProcessId(hwnd_at_pt).pid != obs.fg_pid`, abort burst and force fresh observation (`T2` TOCTOU popup defense!).
2. **Step 2 — Non-Disruptive Execution & UIA Modal Double-Click Prevention:**
   * **UIA `Invoke` / `SetValue` First:** If `click #id` and `node.supports_invoke`: dispatch `Invoke(obs.obs_id, "#id")` to `T2` + flash `250 ms` Ghost Legibility halo.
     * **CRITICAL Win32 Modal & React Pointer Rule:** If `Invoke()` hits `UIA_E_TIMEOUT` (`400 ms`) or `RPC_E_CALL_CANCELED` (which occurs when a button's `BN_CLICKED` handler opens a synchronous Win32 modal `MessageBox` / `Save As` dialog before returning!), **NEVER fall back to `SendInput` on that step**—treat it as *"invoked, modal likely opened"* and transition immediately to `SETTLE_VERIFY` / fresh `OBSERVING`! (Conversely, if `Invoke()` returns `S_OK` immediately on a React/Electron `onPointerDown`-only widget with zero post-settle HWND/UIA/pixel delta, `loop_breaker.py` permits downgrading a subsequent retry to coordinate `SendInput`).
   * **Physical `SendInput` & Surrogate-Safe Unicode Pacing:**
     * Write `shm.inject_active_until_qpc = now_qpc + 40ms` **first**, then `shm.expected_cursor_xy = pack(X_phys, Y_phys)`, then call `SendInput` (`dwExtraInfo = 0x0A070C72`).
     * For `type <text>`: iterate Python `str` **by Unicode codepoint (`for ch in text:`)**, encode `ch.encode("utf-16-le")` (`1` UTF-16 unit for BMP, `2` surrogate units for emoji/non-BMP), and submit all `DOWN`/`UP` `INPUT` structs for that codepoint in **one single atomic `SendInput` call** (never splitting surrogate pairs across `4 ms` inter-character sleeps!).
3. **Step 3 — Safe `open` & Scoped `fs` Primitives + Saga Rollback (`win32_input.py`, `saga.py`):**
   * Executes validated `open` app-aliases via `subprocess.Popen([resolved_exe], shell=False)` (zero CLI flags) and validated `https?://` URLs via `[resolved_default_browser_exe, "--new-tab", validated_url]` (`shell=False`, never arbitrary `ShellExecuteW` on raw strings!).
   * Executes `fs list|move|copy|rename|trash|write` with `shell=False`, staging pre-write backups in `%LOCALAPPDATA%\AutoControl\undo\<task_id>\`, deleting strictly via `send2trash`, recording inverse steps in `SagaLog`, and injecting concise structured output (`FS_OK ...`) into Segment 3.

---

### Subsystem 7 — Dual-Window HUD & 3-Factor UIA-Immune Approve Gate (`autocontrol/ui/`)

1. **`OverlayCanvasWindow` (Click-Through Passive Layer):**
   * Qt flags: `Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput` + `Qt.WA_TranslucentBackground`.
   * Re-asserts Win32 `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` + `SetWindowPos(..., SWP_FRAMECHANGED | SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER)` + `SetWindowDisplayAffinity(hwnd, 0x11)` (`WDA_EXCLUDEFROMCAPTURE`) inside `showEvent`.
2. **`ControlPillWindow` (Interactive Pill + 3-Factor Hardware-Only Approve Gate):**
   * Fixed native top-level surface (`420×160 px` translucent window where only the `260×48 px` pill region is painted when collapsed—**zero native HWND recreation on expand/collapse** so `GWL_EXSTYLE` and `WDA_EXCLUDEFROMCAPTURE` never reset!).
   * **3-Factor Hardware-Only Approve Defense (Passes `T5` Against `SendInput`, `PostMessageW` & UIA `InvokePattern`):**
     1. **Zero UIA Attack Surface:** `Approve` and `Deny` are custom-painted regions on a plain `QWidget` overriding `mousePressEvent`/`mouseReleaseEvent` (**no `QPushButton` and no `QAccessibleActionInterface` `InvokePattern` exists**, and `T2` excludes `os.getpid()`!).
     2. **PySide6 Native `MSG` Filter:** `nativeEventFilter(self, eventType: QByteArray, message: int) -> tuple[bool, int]` captures `GetMessageExtraInfo()` synchronously during **both** `WM_LBUTTONDOWN` and `WM_LBUTTONUP` and rejects `0x0A070C72`.
     3. **Positive Kernel HID Press Proof (Hold-Duration Independent):** On `mousePressEvent` inside the `Approve` hit-rect, records `self._approve_press_qpc = now_qpc()`. Accepts `Approve` on `mouseReleaseEvent` **iff** `modal.epoch_pair == (shm.watchdog_epoch, shm.core_epoch)` **AND** `self._approve_press_qpc > shm.inject_active_until_qpc + 50ms` **AND** **`abs(self._approve_press_qpc - shm.last_hw_left_down_qpc) <= 100ms`** (matching `WM_LBUTTONDOWN` press timestamp against `WatchdogProc`'s kernel `RI_MOUSE_LEFT_BUTTON_DOWN` press timestamp so deliberate 300–800 ms human/accessibility holds never fail!) — *or* `shm.hw_approve_seq` incremented via raw-input-verified physical `Ctrl+Alt+Y`!

---

### Subsystem 8 — Push-to-Talk Local Voice & Universal Barge-In (`T4`, `autocontrol/voice/`)

* **Universal Statechart Barge-In:** Pressing `Ctrl+Shift+Space` (`PttEvent` with `shm.ptt_held == 1`) transitions **from ANY state (`* --> LISTENING`)**: `T1` increments `shm.core_epoch` (canceling any active System 1/2 inference or action queue), sets `shm.armed_state = 0`, snapshots `DeicticAnchor` immediately, and opens the pinned non-Bluetooth internal mic stream (`16 kHz` float32). Releasing `Space` (`shm.ptt_held == 0`) finalizes the utterance and closes the mic handle!
* **`120 ms` Fixed-Bucket Rolling Partials & Safe Standalone Stop Matching:**
  * Uses `SileroVad` + prebuilt `sherpa_onnx.OfflineRecognizer.from_moonshine` (`preprocess.onnx`, `encode.int8.onnx`, `uncached_decode.int8.onnx`, `cached_decode.int8.onnx`, `tokens.txt`; or `from_sense_voice`).
  * **5-Bucket Zero-Padding (Prevents ONNX `MemPattern` Arena Growth Without Custom C++ Builds):** Because the prebuilt `cp312-win_amd64` `sherpa-onnx` wheel configures `Ort::SessionOptions` inside C++, `stt_worker.py` pads rolling partial audio windows strictly to **5 static sample lengths** (`{16_000, 32_000, 64_000, 128_000, 240_000}` samples = `{1s, 2s, 4s, 8s, 15s}` trailing speech), bounding ONNX Runtime's internal memory arena to 5 static buffers (`0 MB` long-run RSS creep!).
  * Runs partial decode every **`120 ms`** during active speech (`~18 ms` CPU → **`<= 180 ms` end-to-end barge-in**).
  * **No `"Cancel"` or PTT `"Stop <Target>"` Self-Sabotage:** Emergency voice stop matches only standalone stop utterances (`r"^\s*(please\s+)?(stop(\s+now)?|abort|auto\s+stop|wait\s+stop)\s*$"`) — avoiding `"cancel"` so *"Click Cancel"* works — and evaluates `120 ms` rolling partials for emergency stop **only during hands-free active execution (`armed_state == 1`)**! During Push-to-Talk (`LISTENING`, `ptt_held == 1`, which already halted active execution at `t = 0 ms` on key-down!), the standalone-stop regex runs **only on the finalized utterance** (`ptt_held == 0`), so saying *"Stop the video"* or *"Stop the timer"* is never truncated mid-sentence on its first 120 ms chunk!

---

### Subsystem 9 — Encrypted RAM Ring Buffer (`M_t`), Flight Recorder & Tracing-JIT AEPs (`autocontrol/memory/`)

1. **`EncryptedRamRingBuffer` (`ring_buffer.py` — Wired to `recall <k>` & Two-Phase Buffer Wipe):**
   * Encrypts up to `30` recent steps' `jpeg_720p_buf` (`bytearray`) using per-session ephemeral **ChaCha20-Poly1305** (`os.urandom(32)`):
     * **Phase A (After Initial System 1 Request — or After `< 45 ms` Shadow Click Query in `GUIDE` Mode):** Wipes `obs.jpeg_720p_buf` in-place (`buf[:] = b"\x00" * len(buf)`), **keeping `obs.crop_source_bgr` intact** while `SYS1_INFER` parses the response and runs any depth-`D=1` `ZoomClick` `384×384` crop!
     * **Phase B (`SYS1_INFER` `finally:` Block):** Immediately wipes `obs.crop_source_bgr` in-place before transitioning to `POLICY_CHECK` / `HALTED`!
   * When `recall <k>` (`k ∈ 1..30`, strictly **relative lookback `k` steps ago**, i.e., turn `t - k`) is emitted, decrypts that single frame on demand and attaches it transiently inside **Segment 4 (`messages[-1]`)** of the next turn (never mutating Segment 3's text-only cache prefix!), wiping the temporary buffer immediately after dispatch.
   * *Threat-Model Precision:* Zero-SSD persistence + RAM encryption protects completely against **disk/file-harvesting user-mode infostealers** (Lumma/RedLine scanning `%LOCALAPPDATA%`); same-UID live `ReadProcessMemory` memory-scraping malware remains an OS user-boundary limitation mitigated by never capturing over `has_auth_or_password_screen`/`is_elevated`/`FLAG_SECURE` windows and wiping buffers on session close.
2. **Hash-Chained RAM Audit Log & Opt-In DPAPI Flight Recorder (`flight_recorder.py`):**
   * Maintains an in-RAM **SHA-256 hash-chained `StepTrace` ring** (200 steps, PII-redacted). Flushes to disk encrypted via **`platform_win32.dpapi_protect()` (`CryptProtectData`)** only when `--record-encrypted-trace` is opted into or when a security `DENY` violation is logged for user review.
3. **Tracing-JIT AEP Macro Store (`aep_store.py` — `FAST_JIT` Specification):**
   * **`AepMacro` Schema (`%LOCALAPPDATA%\AutoControl\aeps\*.json`, DPAPI-signed):**
     * `trigger_key`: `(fg_exe, domain_or_scope, normalized_intent_template)` (deterministic slot-regex matching in `< 1 ms`, e.g., `"export pdf in {app}"` — zero embedding model required!).
     * `steps`: list of `AepStep(precondition_guard, action_template, postcondition_guard)`, where `precondition_guard` requires `(fg_exe_match, title_regex, target_anchor={automation_id, role, semantic_name, rel_rect_tolerance=0.12})`.
   * **Execution & Deoptimization (`FAST_JIT --> POLICY_CHECK` / `SYS1_INFER`):** Each step evaluates `precondition_guard` against a fresh `26 ms` MTA UIA observation and **transitions through `POLICY_CHECK` (`Escrow` + `PolicyShield`)** before `EXECUTING`. If any guard fails (UI updated, popup appeared), `FAST_JIT` halts macro playback at step `i`, injects *"AEP completed steps 1..i-1; resuming live at step i"* into Segment 3, and **deoptimizes seamlessly to `SYS1_INFER`**!

---

### Subsystem 10 — Phase 2 Standalone Android Architecture Parity (`android/`)

Consumes identical `spec/` (`dsl_grammar.gbnf.tmpl`, `policy_rules.json`, `prompts/`, `dsl_test_vectors.json`):
* **Perception:** `AccessibilityService` (`AccessibilityNodeInfo` → `#1..#80` with `tooltipText` → `help_text`) + `TYPE_INPUT_METHOD` live `imeTopY` occlusion guard + silent on-demand **`AccessibilityService.takeScreenshot()`** (`<= 1 Hz`, native `ERROR_TAKE_SCREENSHOT_SECURE_WINDOW` auto-pause on `FLAG_SECURE`, downscaled to `540×1200` JPEG).
* **Inference (`LlamaBridge` NDK JNI):** `llama.cpp` with `GGML_CPU_KLEIDIAI=ON` + `GGML_VULKAN=ON` (`use_mmap=true`, `n_ctx=4096`), `Qwen3.5-0.8B` text-first / `Qwen3.5-2B-Q4_K_M` + `mmproj`, thermal throttling listener (`PowerManager.currentThermalStatus`), and **`90 s` idle `nativeUnloadModel()`**.
* **Safety & Speech:** `SYSTEM_ALERT_WINDOW` STOP pill + `Volume-Down × 2` interrupt, package denylist (`packageinstaller`, `permissioncontroller`, Settings Security/Accessibility/Admin), `sherpa-onnx` AAR (`Moonshine-Tiny`), RAM-only AES-GCM ring buffer (optional `EncryptedFile` via Android Keystore), and optional mTLS home-LAN offload to `CoreHostProc`'s proxy.

---

## 5. Authoritative Repository Layout & Dependency Matrix

### 5.1 Repository File Map (`d:\PP\AutoControl`)
```text
d:\PP\AutoControl\
├── pyproject.toml                      # uv Python 3.12 project, pinned wheels, ruff, mypy, pytest
├── uv.lock                             # Deterministic wheel lockfile
├── docs/                               # 01..11 Research, Security, Methodology & System Design
├── spec/                               # Shared language-neutral contracts (Windows & Android)
│   ├── dsl_grammar.gbnf.tmpl           # Dynamic System 1 GBNF template
│   ├── dsl_test_vectors.json           # 60+ canonical valid/invalid DSL -> AST test vectors
│   ├── policy_rules.json               # Effect lattice, multilingual verbs, app aliases, denylists
│   └── prompts/
│       ├── system1_act.txt             # Immutable Segment 1 prompt (shared by Sys1 & Sys2!)
│       └── system2_verify.txt          # Segment 4 recovery rubric appended on SYS2_RECOVER
├── autocontrol/                        # Windows Phase 1 Python 3.12 Package
│   ├── __main__.py                     # Line 1 DPI-v2 init -> CLI / daemon entrypoint
│   ├── config.py                       # Settings, D:\Models\AutoControl\{bin\cuda,bin\cpu,weights}, SHA-256
│   ├── platform_win32.py               # Isolated Win32 adapter: AC power, Job Objects, DPAPI CryptProtectData
│   ├── core/
│   │   ├── schemas.py                  # Canonical structs, 5-level EffectLevel, RuntimeState, DeviceOperator
│   │   ├── coords.py                   # 4-space DPI/DWM/Win32/Qt/ZoomClick coordinate transforms
│   │   ├── statechart.py               # Explicit FSM + EpochPair, GUIDE_WAIT_CLICK & universal PTT barge-in
│   │   └── orchestrator.py             # T1 asyncio loop consuming DeviceOperator, HaltWaitHandle & HostPlatform
│   ├── watchdog/
│   │   ├── shm.py                      # 128-byte WatchdogShm + HaltWaitHandle (WT_EXECUTEONLYONCE)
│   │   └── win32_watchdog.py           # Standalone -S script: WM_INPUT, PTT/Halt/Approve Hotkeys, 100Hz drift
│   ├── perception/
│   │   ├── operator_win32.py           # Concrete Win32 DeviceOperator implementation
│   │   ├── operator_replay.py          # Deterministic OfflineReplayOperator for tests
│   │   ├── win32_uia.py                # T2 COM MTA IUIAutomation2 + thread-local (obs_id, Element*)
│   │   ├── win32_vision.py             # T3 start_free_threaded WGC, 33ms interval, ZoomClick crop
│   │   └── win32_ocr.py                # Hardened 1080p WinRT OcrEngine + UIA IoU deduplicator
│   ├── brain/
│   │   ├── server_manager.py           # Isolated bin\{cuda,cpu}\llama-server.exe Job Object & D3cold manager
│   │   ├── gbnf.py                     # Per-step dynamic GBNF compiler (N_editable, fs, Guide mark)
│   │   ├── dsl_parser.py               # Canonical DSL -> ActionAST parser (Sys1 & Sys2 post-think)
│   │   ├── prompt_builder.py           # 4-segment message builder + exact /tokenize guard
│   │   ├── client.py                   # HTTP/1.1 non-streaming logprobs Sys1 & Sys2 client
│   │   └── conformal.py                # Temperature scaling + Split Conformal ZoomClick gate
│   ├── safety/
│   │   ├── sanitizer.py                # Control-token & Unicode Bidi/zero-width stripper
│   │   ├── ledger.py                   # Zero-LLM TaskCapabilities, Escrow check, pinned AuthLedger
│   │   └── policy_shield.py            # Effect lattice, multilingual verbs, 600ms/80px icon probe
│   ├── execution/
│   │   ├── win32_input.py              # Modal-safe UIA Invoke/SetValue + surrogate-safe SendInput
│   │   ├── loop_breaker.py             # 2-step state-tuple hash detector + direction postconditions
│   │   └── saga.py                     # Scoped fs tools, Recycle-Bin delete, undo staging & SagaLog
│   ├── voice/
│   │   ├── audio_devices.py            # Non-Bluetooth internal mic selector
│   │   └── stt_worker.py               # T4 PTT Silero VAD + Moonshine-Tiny 120ms rolling partials
│   ├── memory/
│   │   ├── ring_buffer.py              # ChaCha20-Poly1305 RAM-only M_t archive + buffer zeroing
│   │   ├── flight_recorder.py          # Hash-chained RAM StepTrace + opt-in DPAPI disk writer
│   │   └── aep_store.py                # Tracing-JIT AepMacro store, guard matcher & deoptimizer
│   └── ui/
│       ├── overlay_canvas.py           # Click-through Guide boxes & 250ms Ghost Legibility halos
│       └── control_pill.py             # Fixed-HWND auto-dodge pill + 3-factor Approve widget
├── tests/
│   ├── unit/                           # Pure deterministic tests (<2s total, 0 GPU, 0 live clicks)
│   ├── replay/                         # Recorded FlightRecorder trace regression tests
│   ├── security/                       # Automated T1..T12 red-team & invariant suite
│   └── bench/                          # Tier A (10), Tier B (40-50), Tier C (20) harness
└── android/                            # Phase 2 Kotlin + NDK llama.cpp Gradle project
```

### 5.2 Pin-Ready Python 3.12 Dependency Matrix (100% Prebuilt `cp312-win_amd64` Wheels)
* **Runtime (`pyproject.toml`):** `comtypes>=1.4`, `windows-capture>=2.0.1` *(2.0+ required for `window_hwnd` & `NativeMappedFrame`)*, `winrt-runtime`, `winrt-Windows.Media.Ocr`, `winrt-Windows.Graphics.Imaging`, `winrt-Windows.Storage.Streams`, `winrt-Windows.Globalization`, `numpy>=2.0`, `opencv-python-headless>=4.10`, `PySide6-Essentials>=6.8`, `httpx>=0.28`, `sherpa-onnx>=1.10`, `sounddevice>=0.5`, `nvidia-ml-py>=12.560`, `cryptography>=44.0`, `send2trash>=1.8`, `msgspec>=0.19`.
* **Preventing Dual-OpenCV `.venv` Collision:** Because `windows-capture>=2.0.1` declares `Requires-Dist: opencv-python`, set `[tool.uv] override-dependencies = ["opencv-python-headless>=4.10"]` in `pyproject.toml` so `uv sync` installs **only** `opencv-python-headless` into `site-packages/cv2/`.
* **Dev/CI:** `pytest`, `pytest-asyncio`, `ruff`, `mypy`.

---

## 6. Engineering & Development Playbook (Build, Test & Gate Workflow)

1. **Bootstrap:** Initialize Git via `C:\Program Files\Git\cmd\git.exe`, create `.venv` via `uv venv --python 3.12 .venv && uv sync --frozen`, unpack `llama-b*-bin-win-cuda-12.4-x64.zip` + `cudart-llama-bin-win-cuda-12.4-x64.zip` into `D:\Models\AutoControl\bin\cuda\` and `llama-b*-bin-win-cpu-x64.zip` into `D:\Models\AutoControl\bin\cpu\`, and place GGUF + `sherpa-onnx` weights in `D:\Models\AutoControl\weights\` verified by SHA-256 manifest.
2. **Strict Engineering Invariants:**
   * `mypy --strict` + `ruff check` clean across 100% of `autocontrol/`.
   * Zero direct Win32/COM (`ctypes.windll` / `comtypes` / `winrt`) imports inside `core/`, `safety/`, `brain/`, or `memory/` (all OS calls strictly behind `DeviceOperator`, `watchdog/shm.py`, and `platform_win32.py`, enforced by an automated AST import test in `tests/unit/test_import_boundaries.py`).
   * Single-writer thread discipline: `T0` owns Qt widgets; `T1` owns Statechart, `AuthLedger`, `SagaLog`, and `WatchdogShm` Line 0; `WatchdogProc` owns `WatchdogShm` Line 1; `T2` owns all `IUIAutomationElement*` pointers.
3. **4-Layer Verification Gate Per Vertical Slice:**
   * **Unit & Property Gate (`< 2 s`):** Exact 0-pixel coordinate round-trips across negative multi-monitor & `125%/150%` DPI, small-window `ZoomClick` (`cap_w < 384`), GBNF validity across all 48 `(N_uia, N_editable, M_ocr, fs_enabled, vision_enabled, mode)` combinations, surrogate-pair UTF-16 chunking, and 60+ `dsl_test_vectors.json` cases.
   * **Offline Replay Gate (`< 5 s`):** Deterministic `OfflineReplayOperator` regression suite over recorded `StepTrace`s.
   * **Live Hardware & Security Gate (`T1`–`T12`):** Verifies `< 15 ms` P99 halt under heavy Python CPU/GC load (`T1`), TOCTOU popup abort (`T2`), VPI/Conartist blocks (`T3`–`T4`), 3-factor UIA-immune Approve rejection (`T5`), `600 ms`/`80 px` unlabeled-icon & localized button fail-closed blocking (`T11`), and `0 bytes` plaintext SSD persistence (`T12`).
   * **Slice Progression Rule:** Never start Slice $k+1$ until Slice $k$'s automated gate and benchmark criteria pass with recorded JSONL evidence.

---

## 7. Failure-Mode & Degraded-Operation Matrix

| Failure Condition | How Detected | Deterministic Fallback Behavior |
| :--- | :--- | :--- |
| **Target app freezes (hung UI thread)** | `T2` `IUIAutomation2` `400 ms` timeout / `250 ms` `T1` circuit breaker | Set `uia_timed_out=True`; omit `#id` & `set-cmd` in GBNF; proceed on WGC + 1080p WinRT OCR `@id` + `ZoomClick`. |
| **UIA `Invoke()` opens synchronous Win32 modal & times out** | `Invoke()` raises `UIA_E_TIMEOUT` / `RPC_E_CALL_CANCELED` | **Never double-click via `SendInput` fallback**; treat as invoked and enter `SETTLE_VERIFY` / fresh `OBSERVING`. |
| **WinRT OCR language pack missing on host** | `try_create_from_user_profile_languages()` and `available_recognizer_languages` empty | Log startup diagnostic once; set `M_ocr=0` and operate seamlessly via MTA UIA + 720p WGC + `ZoomClick`. |
| **WGC per-HWND capture rejected / window closed** | `on_closed` or `0` frames in `150 ms` | Check `UIPI`/minimized state; fall back to `MonitorFromWindow` 1-based `monitor_index` WGC crop. |
| **`llama-server` exits or AC VRAM drops `< 2.6 GB`** | HTTP socket close / Job Object / NVML check | Increment `core_epoch`, disarm & release modifiers, downgrade `4B -> 2B` (or `Guide Standby`), respawn max 2×. |
| **`CoreHostProc` crashes while `Ctrl`/`Shift` held** | `WatchdogProc` `WaitForSingleObject(parent_handle)` wakes | `WatchdogProc` immediately fires `release_all_modifiers()` (`KEYEVENTF_KEYUP` on all 8 modifier VKs) and exits; Job Object reaps `llama-server`. |
| **Laptop unplugged (AC → Battery)** | `platform_win32.get_ac_power_status()` (`ACLineStatus == 0`) checked *before* NVML | Skip NVML calls, stop `bin\cuda\llama-server.exe`, launch `bin\cpu\llama-server.exe` (`0.8B` text-only, `vision_enabled=False`) so RTX 4050 sleeps in `0 W` `D3cold`. |
| **Fullscreen game or Anti-Cheat (`vgk`/`EAC`/`BEDaisy`) active** | `SHQueryUserNotificationState` + service query | Enter `SUSPENDED_GAME` (`armed_state=3`): stop WGC, disarm input, unload GPU, show passive status until exit. |
