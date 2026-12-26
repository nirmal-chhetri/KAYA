# 04 — OS Internals Deep-Dive: Windows & Android (14–16)

**Revised December 26, 2026.** This chapter describes adapter constraints. [05](./05-safety-and-security.md) governs access and [11](./11-system-and-subsystem-design.md) defines data ownership. Test behavior on the installed OS build, app version and accessibility configuration.

---

## 1. Windows Internals (Phase 1 Target)

### A. Capture scope and ownership

| API | Scope | Use in the experiment |
|---|---|---|
| GDI BitBlt via mss | Desktop region | Timing comparator on synthetic content only |
| DXGI Desktop Duplication | Display | Evaluate only where whole-display access is authorized |
| Windows.Graphics.Capture (WGC) | Window or display | Preferred window path after source approval |

WGC delivers a surface from a frame pool. [ContentSize can differ from the surface](https://learn.microsoft.com/en-us/windows/uwp/audio-video-camera/screen-capture). Reject invalid or clipped geometry. Drop a resize frame until the pool and verified content agree. Check pitch, format, timestamp, generation and origin. Copy the permitted region into a bounded owned slot and release the mapping promptly. No writes into borrowed slots. On switch, retire the old session and wait for confirmed closure outside callback locks.

[Secondary windows](https://learn.microsoft.com/en-us/uwp/api/windows.graphics.capture.graphicscapturesession.includesecondarywindows?view=winrt-26100) may be clipped. Verify a popup independently. [Borderless capture](https://learn.microsoft.com/en-us/uwp/api/windows.graphics.capture.graphicscapturesession.isborderrequired?view=winrt-26100) requires capability and consent. If unavailable, support the visible border or suspend capture. Never widen access silently.

Preserve aspect ratio when resizing toward 1280 × 720. Store padding and scale for the inverse transform. A thumbnail change can schedule a new observation. It cannot prove a committed action or a settled scene.

### B. Windows UI Automation (UIA) — Structured Perception Layer
* Microsoft's COM **UI Automation (`IUIAutomation`)** (accessible via `uiautomation` / `comtypes` in Python) exposes the live accessibility tree of Win32, WPF, UWP, Electron (VS Code, Discord, Slack), and Chromium/Edge browsers (when accessibility is active).
* On a [dedicated MTA thread](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading) build one bounded cache request using the 13 base properties in 11. [Scroll availability is 30034](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-control-pattern-availability-propids), while 30037 denotes Selection. Explicitly request IsPassword before reading it from the cache.
* The [Windows probe](./12-slice0-hardware-feasibility-results.md) set `sys.coinit_flags = 0` before the first `comtypes` import. Initialize the dedicated worker explicitly if the wrapper has not done so there. Track ownership and balance every successful [CoInitializeEx](https://learn.microsoft.com/en-us/windows/win32/api/combaseapi/nf-combaseapi-coinitializeex), including `S_FALSE`, on that same thread. Reject an incompatible apartment.
* Admit one outstanding pass. A caller timeout does not interrupt every provider call. Keep ownership until completion, discard obsolete callbacks and disable dependent effects while blocked.
* For an authorized address control in browser chrome, the probe obtained the value through `GetCurrentPattern` followed by a typed `QueryInterface`. Check the live element and both results. The observed strings omitted the scheme. Leave `fg_verified_origin` unset and deny origin-dependent grants or navigation until independently resolved; store the raw string only in `fg_display_address` so restriction and denylist checks still fire on scheme-less Chrome/Brave addresses.
* Protect focus, ancestry, warning text, supported parent controls and popup evidence before reducing model input. Include editable, custom, virtualized and scrolling containers in coverage tests. Names and boxes do not establish action semantics.
* [Desktop WinRT OCR](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr?view=winrt-26100) has a package identity requirement for supported use. Check languages, geometry and clearance. Missing required evidence means unknown.

### C. DPI Awareness, Multi-Monitor Coordinates & `SendInput`
Enable per-monitor DPI v2 before creating windows or importing toolkits that can establish a conflicting mode. Use [Qt device-independent geometry](https://doc.qt.io/qt-6/highdpi.html) on the target display. Map model coordinates through content, crop, display and virtual-desktop transforms as in chapter 11. Keep one-pixel extents inside bounds, reject empty frames and test negative coordinates across mixed DPI.

[SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput) serializes an array of events. It does not bind a series of calls to one control. UIPI restricts delivery to higher-integrity applications. Stay at ordinary integrity, refuse elevated targets and treat partial delivery as unresolved. Preserve existing user-held keys. Keep UTF-16 surrogate pairs together and test IME, layout and control-specific behavior. Do not guess whether an application received text.

### D. Click-Through Transparent HUD Overlay
Use a passive nonactivating overlay and an independent interactive control. Verify [display affinity](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowdisplayaffinity) on each handle after presentation, then test captured output. A successful call alone cannot establish privacy. [HTTRANSPARENT](https://learn.microsoft.com/en-us/windows/win32/inputdev/wm-nchittest) specifies same-thread forwarding. Test actual cross-process hit regions, negative coordinates and accessibility actions. Keep decisions stationary.

The two-window PySide6 test at 1920 × 1080 and 125% scaling reported zero coordinate error and no magenta marker pixels in the capture. First confirm the marker is visible with exclusion disabled on a synthetic fixture. Repeat on each backend after window recreation, monitor movement and DPI changes. Missing positive controls make exclusion inconclusive.

### E. Native telemetry and power

Declare argument and return types before calling Windows APIs. Preserve pointer width for [mapped addresses](https://learn.microsoft.com/en-us/windows/win32/api/memoryapi/nf-memoryapi-mapviewoffile) and handles. [GetProcessMemoryInfo](https://learn.microsoft.com/en-us/windows/win32/api/psapi/nf-psapi-getprocessmemoryinfo) returns BOOL. Check success before consuming [WorkingSetSize and PrivateUsage](https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-process_memory_counters_ex). Treat a failed sample as unavailable. Do not turn it into zero usage.

The CPU-only run left the VRAM reading unchanged while reporting 1.84 W. Verify [D3cold](https://learn.microsoft.com/en-us/windows-hardware/drivers/kernel/supporting-d3cold-in-a-driver) independently. Keep CUDA and NVML out of the CPU-only path and compare against an idle control with the same monitoring enabled.

---

## 2. Android Internals (Phase 2 Target — Standalone On-Device)

Designing Phase 1 with Android's real-world constraints in mind prevents painful rewrites later.

### A. Perception: `AccessibilityService` + `MediaProjection`
1. With explicit user permission inspect accessibility nodes for a supported package, profile and display. Match role, view ID, text, content description and available actions only where authorized. Report discovery, actionability and verified success separately. Window events invalidate observations.
2. Prefer a scoped [window screenshot](https://developer.android.com/reference/android/accessibilityservice/AccessibilityService#takeScreenshotOfWindow(int,%20java.util.concurrent.Executor,%20android.accessibilityservice.AccessibilityService.TakeScreenshotCallback)) when supported. A successful display screenshot cannot clear every visible window. Block secure, unknown and system content independently, including text. Enforce one scheduler and a one-second minimum between all attempts. Retire obsolete callbacks and close every buffer.
3. [MediaProjection](https://developer.android.com/media/grow/media-projection) is a distinct user-consented session with foreground-service and stop handling. Never activate it as an automatic fallback. Record the actual orientation, bounds, crop and scale when targeting 540 × 1200.

### B. Execution: `dispatchGesture` + `ACTION_SET_TEXT` + Native Intents
* Prefer an authorized semantic action with a fresh node and supported operation. For `ACTION_SET_TEXT` verify focus, editability, protection and resulting value without retaining sensitive content. Recheck after keyboard and layout changes.
* [Gesture dispatch](https://developer.android.com/reference/android/accessibilityservice/AccessibilityService#dispatchGesture(android.accessibilityservice.GestureDescription,%20android.accessibilityservice.AccessibilityService.GestureResultCallback,%20android.os.Handler)) may interrupt an ongoing gesture. Yield to user activity. Verify application state independently of dispatch and gesture callbacks.
* Back, Home and Recents can change context or discard work. Gate them by consequence. Require a recognized handler and verified outcome for intents. [AppFunctions](https://developer.android.com/ai/appfunctions) cannot be assumed to provide universal cross-app control.

### C. Distribution and device constraints

| Decision | Required evidence |
|---|---|
| Distribution | [Google Play policy](https://support.google.com/googleplay/android-developer/answer/10964491) restricts autonomous initiation, planning and execution using AccessibilityService. The verified accessibility-tool exception is limited to qualifying core functionality. Choose channel and permitted feature set before rollout. |
| Permission loss | Explain requested access, respect restricted settings and system prompts, stop on revocation. Never automate self-grant or require disabling battery protection. |
| Recording and overlays | Honor secure windows and recording indicators. Ensure STOP stays available without obscuring consent UI. Handle overlay loss. |
| Lifecycle | Exercise [process death](https://developer.android.com/guide/components/activities/process-lifecycle), disconnect, restart, [thermal states](https://developer.android.com/games/optimize/adpf/thermal) and [16 KB pages](https://developer.android.com/guide/practices/page-sizes) for every native dependency. |
| Microphone | Verify [foreground service and while-in-use requirements](https://developer.android.com/develop/background-work/services/fgs/service-types) for target SDK and handle interruption. |
