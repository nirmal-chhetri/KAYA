# 04 — OS Internals Deep-Dive: Windows & Android (14–16)

Controlling a real operating system reliably—without flaky coordinates, silent permission failures, or CPU stalls—requires designing around the exact OS APIs and security boundaries on both platforms.

---

## 1. Windows Internals (Phase 1 Target)

### A. Screen Capture: Why `Windows.Graphics.Capture` (WGC) Beats `mss`

| API | Mechanism | Typical Latency | CPU / GPU Overhead | Per-Window HWND | Push on Frame Change |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **`mss` (Win32 GDI `BitBlt`)** | Copies framebuffer GPU → CPU bus synchronously | 15–50 ms+ | High CPU spikes; causes stutter in GPU-accelerated apps | No (full monitor + crop) | No (polling) |
| **DXGI Desktop Duplication (DDA)** | DirectX DWM texture mirror (`ID3D11Texture2D`) | **< 5 ms** | Very low (VRAM) | No (whole monitor only) | Dirty-rect metadata |
| **`Windows.Graphics.Capture` (WGC)** | WinRT DWM composition swapchain (`windows-capture` Rust/Python crate) | **< 5 ms** | **Lowest** (zero-copy primitives) | **Yes** (even occluded windows) | **Yes** (native push model) |

* **Architectural Choice:** Use **`Windows.Graphics.Capture` (`windows-capture`)** as primary capture (push-based, low overhead, works per-monitor or per-window) with a clean fallback adapter to `dxcam` (DXGI) or `mss` for compatibility.
* **Frame Normalization & Delta Gating:**
  * Downscale captured frames to **1280×720** (keeping aspect ratio) before VLM encoding so visual tokens stay tightly bounded (~600–1,000 tokens instead of 3,500+).
  * Compute a cheap grayscale thumbnail hash/MAE diff on CPU (<1 ms). Emit a `ScreenChanged` event only when pixel delta exceeds threshold *or* after an action settles (~300–500 ms stabilization window).

### B. Windows UI Automation (UIA) — Structured Perception Layer
* Microsoft's COM **UI Automation (`IUIAutomation`)** (accessible via `uiautomation` / `comtypes` in Python) exposes the live accessibility tree of Win32, WPF, UWP, Electron (VS Code, Discord, Slack), and Chromium/Edge browsers (when accessibility is active).
* **What UIA gives us in <30 ms on CPU:**
  * Control type (`Button`, `Edit`, `MenuItem`, `TabItem`, `ListItem`, `Hyperlink`), `Name`, `AutomationId`, `Value`, enabled/focused states, and exact **screen bounding rectangle** `(left, top, right, bottom)`.
  * Direct non-pixel invocation patterns (`InvokePattern`, `ValuePattern.SetValue`, `ScrollPattern`) when appropriate—faster and immune to minor layout shifts.
* **Filtering Strategy (Critical for Small Models):** Raw UIA trees can contain thousands of nested layout containers. We prune strictly to **visible, on-screen, leaf interactive nodes** (capped at e.g. top 60–80 elements in the active window + taskbar), assigned short integer IDs (`[1]`, `[2]`, ...) that can be optionally drawn as compact **Set-of-Mark (SoM)** tags on the downscaled frame!

### C. DPI Awareness, Multi-Monitor Coordinates & `SendInput`
* **Per-Monitor DPI Awareness v2 (`SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)`):** MUST be called at process startup! Otherwise Windows virtualizes coordinates on 125%/150% laptop displays (extremely common on 14"–16" RTX 4050 laptops), causing every click to miss by 25–50%.
* **Native `SendInput` via Win32 `ctypes`:**
  * Normalized `0..1000` model coordinates map cleanly to Win32 `MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK` (`0..65535` space across single or multi-monitor virtual desktop).
  * Supports `KEYEVENTF_UNICODE` for reliable Unicode text injection independent of keyboard layout, plus standard virtual-key chords for hotkeys (`Ctrl+C`, `Win+R`, `Alt+Tab`).
* **UIPI (User Interface Privilege Isolation) Gotcha:**
  * Windows silently drops `SendInput` calls from a standard-privilege process targeted at an **elevated (Administrator)** window (Task Manager, elevated PowerShell, UAC prompts, admin installers).
  * **Policy:** AutoControl runs at **standard user privilege by default** (a major built-in safety boundary—an injected prompt can *never* click UAC or modify admin tools!). The HUD detects when the foreground window is elevated (`OpenProcessToken` / integrity check) and explicitly notifies the user: *"Target window is elevated — manual control required."*

### D. Click-Through Transparent HUD Overlay
* Implemented via **PySide6** (Qt6) or Win32 layered window using `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE` (with `WDA_EXCLUDEFROMCAPTURE` via `SetWindowDisplayAffinity`!):
  * **`SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)`** is a huge trick: it makes the AutoControl floating HUD and click-ripple overlay **invisible to WGC screen capture**, so the VLM never confuses its own overlay UI for an app button! (Only intentional Set-of-Mark tags drawn in memory are shown to the VLM.)

---

## 2. Android Internals (Phase 2 Target — Standalone On-Device)

Designing Phase 1 with Android's real-world constraints in mind prevents painful rewrites later.

### A. Perception: `AccessibilityService` + `MediaProjection`
1. **`AccessibilityService` (`AccessibilityNodeInfo`):**
   * Gives live structured XML/node tree (`viewIdResourceName`, `text`, `contentDescription`, `className`, `isClickable`, `isEditable`, `boundsInScreen`) at near-zero battery/CPU cost.
   * Covers ~85–90% of standard Android UIs (Settings, Messages, WhatsApp, Chrome, Calendar, Gmail, Spotify) **without even needing the vision encoder**—enabling an ultra-fast **text-only Accessibility mode** (`Qwen3.5-0.8B/2B` text pass) when visual pixels aren't needed!
   * Event-driven: `onAccessibilityEvent(TYPE_WINDOW_STATE_CHANGED | TYPE_WINDOW_CONTENT_CHANGED)` notifies the agent when the UI actually settles.
2. **`MediaProjection` + `VirtualDisplay` + `ImageReader`:**
   * Needed as visual fallback for games, WebViews, Flutter/Compose canvases with missing semantics, or visual verification.
   * Downscale directly at `VirtualDisplay` creation to **540×1200** (or 0.5× native density)—empirically shown in `BlinkAgent` to be the exact accuracy/latency sweet spot on Android!
   * **Foreground Service Requirement (Android 14–16):** Must run inside an active `foregroundServiceType="mediaProjection"` service with a persistent notification; user must grant the system consent dialog at session start (Android 14+ also allows single-app or full-screen projection).

### B. Execution: `dispatchGesture` + `ACTION_SET_TEXT` + Native Intents
* **`AccessibilityService.dispatchGesture(GestureDescription)`:** Injects smooth taps, long-presses, and curved swipes/scrolls at pixel coordinates (Android 7.0+).
* **`ACTION_SET_TEXT` on editable `AccessibilityNodeInfo`:** Directly sets field text without popping up or tapping the slow virtual keyboard (used by `BlinkAgent`).
* **Global System Actions:** `performGlobalAction(GLOBAL_ACTION_BACK | HOME | RECENTS | NOTIFICATIONS)` — deterministic, 0 vision tokens.
* **Hybrid OS-Native Actions (`FireAnt` / `MobiCLI` / `Android AppFunctions`):**
  * Launch apps directly via `PackageManager.getLaunchIntentForPackage()`, open URLs/settings/maps/dialer via standard Android `Intent`s, and integrate **Android AppFunctions** (Jetpack API) as apps adopt it.

### C. Modern Android (13–16) Hard Security Constraints — Plan Around These!

| Constraint | Android Behavior (Android 13–16) | AutoControl Design Strategy |
| :--- | :--- | :--- |
| **Sideloaded "Restricted Settings"** | Sideloaded APKs have `AccessibilityService` and `SYSTEM_ALERT_WINDOW` greyed out by default. | Provide a clean in-app onboarding checklist guiding the user to: **App Info → ⋮ (top-right) → Allow restricted settings**, then enable Accessibility. |
| **`FLAG_SECURE` & `setContentSensitivity()`** | Banking apps, password managers, DRM video, and Android 15/16 sensitive sub-views render **pure black** in `MediaProjection` and redact sensitive nodes/fields. | **Respect completely (never try to bypass!).** Detect black/secure frames or password inputs (`isPassword == true`), immediately pause execution, and hand control to the user with a HUD banner (*"Protected screen — manual input required"*). |
| **Screen Recording Detection** | Android 15+ apps can register `ScreenRecordingCallback` when `MediaProjection` is active. | Keep `MediaProjection` **on-demand** (only spin up when Accessibility tree lacks needed visual info or user enables Visual Mode), rather than recording continuously when Accessibility alone works. |
| **Low Memory Killer (LMK) & Thermals** | Android aggressively kills background apps using >2.5–4 GB RAM. | Run as an explicit Foreground Service (`mediaProjection` / `microphone`), cap model footprint to **~1.5–2.2 GB** (`Qwen3.5-2B` Q4_K_M or `0.8B` text-first), and unload weights automatically after configurable idle timeout (e.g. 5 min). |
