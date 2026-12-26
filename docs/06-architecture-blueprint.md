# 06 — AutoControl System Architecture Blueprint

This document defines the concrete engineering architecture for **AutoControl**—synthesizing our research on OpenAI Skydive, `MiniSkydive`, `BlinkAgent`, `FireAnt`, `ExecDroid`, `LedgerGate`, `MobileGrail`, and `Vigil` into a clean, modular, **100% local (zero-API)** system spanning **Windows (Phase 1)** and **Standalone Android (Phase 2)**.

---

## 1. Core Architectural Principles

1. **Zero Cloud APIs:** Every component—VLM inference, streaming STT, UI tree extraction, safety verification, and session memory—runs locally on user hardware.
2. **Decoupled Full-Duplex Runtime (`MiniSkydive`):** Continuous audio + visual perception threads run independently from action execution, enabling proactive actions while speaking and instant cancellation on barge-in.
3. **Single-Model System 1 + System 2 (`MiniSkydive` + `Qwen3.5`):** One local model weight (`qwen3.5:4b` on PC; `qwen3.5:2b` on Android) switches between **System 1 (`think=false`)** for immediate line-by-line action bursts and **System 2 (`think=true`, low effort)** for post-action verification, error recovery, and history recall.
4. **Hybrid Perception & Execution (`BlinkAgent` + `FireAnt` + `MobiCLI`):**
   - Prefer structured OS trees (**batched COM `FindAllBuildCache`** Windows UIA / Android `AccessibilityNodeInfo`) + **Windows built-in WinRT OCR (`Windows.Media.Ocr`)** and native OS primitives (launch app, `ACTION_SET_TEXT`, URL open) whenever available.
   - Fall back seamlessly to **active-window `HWND` WGC frames** (or 1280×720 PC / 540×1200 Android) + **Coarse-to-Fine 1:1 `384×384` `ZoomClick` Cropping** (`min(384, cap_w) × min(384, cap_h)`) for small desktop icons and canvas/custom UIs.
5. **GBNF-Constrained Line-by-Line Action DSL & KV-Cache-Aligned Prompting (`MiniSkydive` + `BlinkAgent`):**
   - Minimizes decoded tokens (crucial for mobile NPU/GPU decode bottlenecks and sub-second desktop responsiveness) and allows streaming execution on every newline!
   - Passes a **per-step dynamic GBNF grammar** to `llama-server` during System 1 (`think=OFF`) constraining valid verbs and live `#id`/`@id` bounds at token-sampling time (**0% syntax errors and 0% hallucinated out-of-range element IDs by construction**).
   - Enforces a **strict KV-cache-preserving prompt layout** (100% static prefix → immutable goal + `DeicticAnchor` → epoch-batched history → dynamic `AuthLedger`/timestamp/screen strictly at the suffix) + client-side `num_ctx` token budgeting and high-precision `mmproj` (`BF16`/`Q8_0`).
6. **Statechart Concurrency, Pinned Authorization Ledger & RAM-First Archive (`MiniSkydive` + `LedgerGate` + `MobileGrail` + `Escrow`):**
   - Runs the full-duplex core as an **explicit finite statechart with monotonic `(session_epoch, turn_gen)`** checked atomically at the Executor and Approve UI—preventing stale System 2 recoveries or late approvals from racing against barge-in or kill-switch interrupts.
   - Zero-LLM rule-based epoch compaction strips raw images from older turns while archiving recent frames strictly in a **RAM-only encrypted ring buffer (`M_t`) by default** (zero plaintext SSD screenshots against user-mode infostealers; optional DPAPI/Keystore disk replay).
   - Security authorization state lives in a pinned ledger immune to compaction, enforced by an **Algebraic Effect Lattice**, **Escrow clean-state target checks**, **multilingual + fail-closed icon-only Policy Shield**, **TOCTOU focus re-verification**, and **Layer 1–7 hardening** (see [05-safety-and-security.md](./05-safety-and-security.md), [07-blind-spots-and-mitigations.md](./07-blind-spots-and-mitigations.md), and [10-methodology-intuitive-scientific-engineering.md](./10-methodology-intuitive-scientific-engineering.md)).
7. **Human-Centered Co-Pilot UX (Guide Mode First + Deictic Pointing + Ghost Legibility):**
   - Treats **Guide Mode** (non-destructive visual highlighting with zero input injection) as a first-class shipping feature for unfamiliar UIs and sensitive portals—while collecting empirical click calibration data.
   - Captures a **`DeicticAnchor`** (live cursor `(x, y)`, UIA node under cursor, active selection) on every Push-to-Talk summon (*"put-that-there"*), and renders a brief `250 ms` **Ghost Legibility halo** on invisible UIA/OS actions so the user retains effortless situational awareness without mousejacking.

---

## 2. High-Level System Architecture

```mermaid
flowchart TB
    subgraph Inputs["Async Perception Layer (CPU)"]
        V["Streaming Voice Thread<br/>sherpa-onnx (Moonshine / SenseVoice) + Silero VAD"]
        S["Screen Watcher Thread<br/>WGC (Windows) / MediaProjection (Android)<br/>Downscale + Pixel Diff"]
        T["Accessibility Tree Extractor<br/>Windows UIA / Android AccessibilityNodeInfo"]
    end

    subgraph Core["Shared Full-Duplex Core Engine (Statechart + gen_id)"]
        BUS["Statechart & Interrupt Controller<br/>wake(t) · monotonic (epoch, gen) · DeicticAnchor"]
        LEDGER["Pinned Authorization Ledger<br/>(Authorized Goal, Params, Effect Scope, Commits)"]
        CTX["Bounded Rolling Context H_t<br/>(Recent Frames + Pruned Text Logs)"]
        MEM["RAM-Only Encrypted Ring Buffer M_t<br/>(Zero-SSD Default · Optional DPAPI Flight Recorder)"]
        AEP["Tracing-JIT Workflow Cache (AEPs)<br/>(Guarded Macros -> Deoptimize to VLM on Drift)"]
    end

    subgraph Brain["Local Model Runtime (RTX 4050 6GB / Battery 780M 0.8B / Android llama.cpp)"]
        S1["System 1: Fast Mode (think=OFF + GBNF Grammar)<br/>Streams valid compact line-by-line DSL"]
        S2["System 2: Post-Action Verify (think=ON)<br/>Verifies post-action frame, semantic drift, recall"]
    end

    subgraph Exec["Safety & OS Execution Layer"]
        SHIELD["Deterministic Policy Shield (~2ms)<br/>Effect Lattice · Multilingual/Icon Fail-Closed · TOCTOU"]
        KILL["GIL-Free Hardware Watchdog (<10ms)<br/>WM_INPUT Raw Input · RegisterHotKey · Android Stop Pill"]
        ACT["Platform Operator<br/>Win32 SendInput + MTA UIA / Android AccessibilityService"]
        HUD["Transparent HUD Overlay<br/>Status Pill · Ghost Legibility Halo · Guide Mode · Captions"]
    end

    V --> BUS
    S --> BUS
    T --> BUS
    BUS --> CTX
    BUS -->|barge-in stop| KILL
    LEDGER --> S1
    LEDGER --> S2
    CTX <--> S1
    CTX <--> S2
    MEM <-->|recall_history| S2
    AEP -.->|fast match| SHIELD
    S1 -->|line-by-line stream| SHIELD
    S2 -->|verified plan / tool| CTX
    KILL -->|abort queue| ACT
    SHIELD -->|approved| ACT
    SHIELD -->|overlay / confirm prompt| HUD
    ACT -->|post-action screen| S
```

---

## 3. Unified Cross-Platform Action DSL (Shared by Windows & Android)

Inspired by `MiniSkydive`'s streaming line-by-line commands and `BlinkAgent`'s token-minimization findings, the VLM emits **one compact command per line** (no verbose markdown or nested JSON boilerplate in System 1).

Coordinates are **normalized `0..1000`** (`x` left-to-right, `y` top-to-bottom), or reference an **Accessibility Element ID `#id`** directly!

| Command | Syntax | Example | Description |
| :--- | :--- | :--- | :--- |
| **Click Element (Preferred)** | `click #<id>` | `click #14` | Clicks center of Accessibility node `#14` (immune to coordinate drift!). |
| **Click Coords (Fallback)** | `click <x> <y> [left\|right\|double]` | `click 420 185` | Clicks normalized coordinate `(x, y)` (supports optional coarse-to-fine zoom). |
| **Hover (Menus/Tooltips)** | `hover <x> <y>` or `hover #<id>` | `hover #8` | Moves cursor without clicking to reveal hover-only menus/tooltips. |
| **Type / Set Text** | `type <text>` or `set #<id> <text>` | `set #7 quarterly report` | Uses direct `ValuePattern`/`ACTION_SET_TEXT` if `#id` given, else `KEYEVENTF_UNICODE` keystrokes (never pollutes clipboard). |
| **Hotkey / System Key** | `key <combo>` | `key ctrl+s` / `key back` | OS keyboard chord (Windows) or global system key (`back`, `home`, `recents` on Android). |
| **Scroll / Swipe** | `scroll <x> <y> <dy>` / `swipe <x1> <y1> <x2> <y2>` | `scroll 500 500 -400` | Scrolls wheel (Windows) or dispatches gesture swipe (Android). |
| **Launch App / URL** | `open <target>` | `open notepad` / `open https://...` | Hybrid OS-native shortcut (skips 3–5 GUI clicks!). |
| **Visual Overlay (Guide)** | `mark #<id> <label>` or `mark <x1> <y1> <x2> <y2> <label>` | `mark #14 Export` | Draws non-destructive Guide highlight box & label on the HUD (`x1 y1 x2 y2` in `0..1000`; valid terminal step in Guide Mode). |
| **Scoped File Tool** | `fs <op> <json_args>` | `fs trash {"path":"..."}` | Scoped local `list`/`move`/`copy`/`rename`/`trash`/`write` (`shell=False`, Recycle-Bin + Saga rollback). |
| **Recall Frame** | `recall <step>` | `recall 3` | Decrypts recent frame `<step>` from `EncryptedRamRingBuffer` on demand. |
| **HUD Caption Reply** | `say <short message>` | `say Opening Settings now` | Renders live caption bubble in HUD (avoids speaker→mic echo). |
| **Wait / Settle** | `wait <ms>` | `wait 600` | Explicit settle pause for loading animations. |
| **Finish / Clarify** | `done <summary>` / `ask <question>` | `done Saved the file` | Completes active task or asks user a concise question. |

*Notice the token efficiency:* `click #14` is **3 tokens** (~30 ms on RTX 4050; ~300 ms on mobile NPU) versus ~35–98 tokens for JSON + CoT!

---

## 4. Platform Operator Abstraction (Shared Core, Swappable OS Drivers)

Both Windows and Android implement the same async `DeviceOperator` interface (authoritative full definition in [11-system-and-subsystem-design.md](./11-system-and-subsystem-design.md)):

```python
class DeviceOperator(Protocol):
    async def observe(self, *, need_image: bool = True, force_ocr: bool = False) -> ObservationBundle: ...
    async def capture_deictic_anchor(self) -> DeicticAnchor: ...
    async def execute(self, action: ActionAST, obs: ObservationBundle) -> ExecResult: ...
    def render_hud(self, view_model: HudViewModel) -> None: ...
```

| Capability | Windows Driver (`autocontrol/perception/` & `execution/`) | Android Driver (`android/app/.../driver/`) |
| :--- | :--- | :--- |
| **Screen Capture** | `Windows.Graphics.Capture` (`windows-capture` `start_free_threaded()`, `33 ms` interval, `DWMWA_EXTENDED_FRAME_BOUNDS`, excludes HUD via `WDA_EXCLUDEFROMCAPTURE`) | Silent **`AccessibilityService.takeScreenshot()`** (on-demand ≤ 1 Hz, native `ERROR_TAKE_SCREENSHOT_SECURE_WINDOW` on `FLAG_SECURE`, downscaled to 540×1200) |
| **UI Tree & Local OCR** | **Isolated COM MTA thread** batched `IUIAutomation2` (`FindAllBuildCache`, `ConnectionTimeout=250ms`, `TransactionTimeout=400ms`, ~26 ms) + Windows built-in **`Windows.Media.Ocr`** (1080p, ~156 ms CPU) | `AccessibilityService` (`AccessibilityNodeInfo` tree, primary zero-popup layer) |
| **Input Injection** | Per-Monitor-DPI-v2 Win32 `SendInput` (`KEYEVENTF_UNICODE` per-codepoint) + modal-safe UIA `Invoke`/`SetValue` + atomic `EpochPair` & TOCTOU `HWND` re-check | `AccessibilityService.dispatchGesture` + `ACTION_SET_TEXT` + `performGlobalAction` + IME-inset guard |
| **Native Shortcuts** | Validated closed `app_aliases` & `https?://` launch (`subprocess.Popen(..., shell=False)`, zero raw `ShellExecute`), scoped `fs` tools (Win32 Job Objects, Recycle-Bin + Saga rollback) | `PackageManager` launch intent, deep links |
| **Overlay HUD** | Dual-window PySide6 HUD (`OverlayCanvasWindow` click-through + `ControlPillWindow` auto-dodge & 3-factor UIA-immune Approve) + `250 ms` Ghost Legibility halo | `SYSTEM_ALERT_WINDOW` minimal non-obscuring pill + transparent canvas |
| **Kill Switch** | **GIL-free `WM_INPUT` + `RegisterHotKey` + `100 Hz` `GetCursorPos()`** watchdog (`Esc×2` + Precision-Touchpad-safe drift `> 60 px` + forced modifier `KEYUP` + anti-cheat auto-suspend) | Floating always-on-top red STOP button + Volume-Down double-press |
| **Local Inference** | Isolated `bin\cuda\llama-server.exe` (+`cudart` DLLs) & `bin\cpu\llama-server.exe` (`127.0.0.1:8081` + Bearer auth + **System 1 GBNF grammar** + `stream=false` `logprobs`) + **Battery-first watchdog** (`Qwen3.5-4B` AC / `2B` Quiet / **`0.8B` text-only via `bin\cpu\llama-server.exe` AVX-512 on battery keeping RTX 4050 in `0 W` `D3cold`**) | Embedded `llama.cpp` JNI (`0.8B` text-first / `Qwen3.5-2B` Q4_K_M on-demand, auto-unload `90 s`) + **optional encrypted LAN offload to `CoreHostProc` mTLS proxy** |
| **Local Voice** | **Push-to-Talk default (`Ctrl+Shift+Space`)** + optional wake-word (`openWakeWord`) + `sherpa-onnx` (`Moonshine-Tiny`/`Base` or `SenseVoice-Small`) | **Tap-to-Talk default** + `sherpa-onnx` Android AAR (`Moonshine-Tiny` + Silero VAD) |

---

## 5. Phased Implementation Roadmap

### Phase 1 — Windows Desktop MVP (`d:\PP\AutoControl`)
* **Milestone 1.1 — Foundations & Protocol:** `uv` Python 3.12 project, `spec/` (`dsl_grammar.gbnf.tmpl`, multilingual `policy_rules.json`), `autocontrol/core/schemas.py` (Statechart + `EpochPair`, Algebraic Effect AST, `ActionAST`/`AffordanceNode`/`AuthLedger`/`DeicticAnchor` schemas), unit tests.
* **Milestone 1.2 — Local Perception & Input Drivers:** `Windows.Graphics.Capture` screen watcher with pixel-diffing, **isolated COM MTA `IUIAutomation2`** (`250/400 ms` timeouts) + 1080p WinRT OCR fusion, DPI-aware Win32 `SendInput` + UIPI elevation detector.
* **Milestone 1.3 — Safety & Kill-Switch First:** **GIL-free `WM_INPUT` Raw Input + `RegisterHotKey` watchdog** (`Esc×2` + mouse override + forced modifier `KEYUP`), multilingual/icon-only fail-closed Policy Shield, `AuthLedger`, Recycle-Bin + Saga rollback, and **RAM-only encrypted `M_t` ring buffer**.
* **Milestone 1.4 — Local Brain (`Qwen3.5` via `llama-server`):** Local `llama-server` setup with models on `D:\`, **Gated DeltaNet cache parity test**, **per-step GBNF-constrained** System 1 streaming + post-action System 2 verification + zero-LLM rolling compaction + battery `0.8B` CPU/780M `D3cold` path.
* **Milestone 1.5 — Guide Mode HUD & Streaming Local Voice:** PySide6 click-through HUD (**Guide Mode** highlights + `250 ms` Ghost Legibility halo + auto-dodge status pill + Approve/Deny banner), plus Push-to-Talk `sherpa-onnx` (`Moonshine-Tiny` / `SenseVoice`) + `DeicticAnchor` cursor/selection capture + Bluetooth-safe internal mic filter.
* **Milestone 1.6 — 3-Tier Evaluation, Conformal Calibration & Flight Recorder:** Ship the **Event-Sourced Flight Recorder + Offline Replay Simulator**, compute **Split Conformal click-confidence calibration** from Guide Mode runs, and run the **3-tier benchmark suite** (Tier A: 10-task CI smoke/latency regression; Tier B: 40–50 stratified real-app tasks tracking P50/P95/P99 latency, VRAM/RAM, Joules/task, and paired McNemar's significance; Tier C: 20 perturbation + security tests `T1`–`T12` from [05-safety-and-security.md](./05-safety-and-security.md)) before enabling everyday autonomy.

### Phase 1.5 — Reusable Workflow Compilation (Tracing-JIT AEPs, `ExecDroid`-Inspired)
* Add local **Agentic Execution Program (AEP)** recorder/cache storing multi-modal anchor guards (`AutomationId` + semantic `Name` + role): recurring routines execute in `< 200 ms` with zero VLM calls and **deoptimize cleanly back to the VLM** if any app update breaks a guard.

### Phase 2 — Standalone On-Device Android App (`d:\PP\AutoControl\android\`)
* **Milestone 2.1 — Kotlin App Skeleton & Onboarding:** Foreground Service, AccessibilityService + Restricted Settings setup guide, `SYSTEM_ALERT_WINDOW` floating pill + Stop button, `FLAG_SECURE` detector.
* **Milestone 2.2 — Accessibility-First On-Device Loop:** `AccessibilityNodeInfo` serializer + IME-inset guard + `llama.cpp` KleidiAI/Vulkan JNI running `Qwen3.5-0.8B`/`2B` (text-only fast path first, proving ultra-fast on-device control without burning battery).
* **Milestone 2.3 — On-Demand Visual Grounding + Offline Voice:** Add silent **`AccessibilityService.takeScreenshot()`** (`ERROR_TAKE_SCREENSHOT_SECURE_WINDOW` aware) + `Qwen3.5-2B` vision projector (`mmproj`) fallback + `sherpa-onnx` Android AAR (`Moonshine-Tiny`) + Android Keystore privacy.
* **Milestone 2.4 — Mobile Safety & NPU Optimization:** Port deterministic Policy Shield + `AuthLedger`, verify LMK/thermal (`currentThermalStatus`) behavior, optional encrypted home-LAN PC offload, and explore LiteRT-LM / ExecuTorch QNN NPU acceleration.
