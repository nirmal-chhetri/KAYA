# 08 — Engineering Playbook: How to Overcome Every Bottleneck & Blind Spot

**Last updated:** December 25, 2026  
This document converts every blind spot identified in [07-blind-spots-and-mitigations.md](./07-blind-spots-and-mitigations.md) into **concrete, verified engineering solutions**—backed by live benchmarks run directly on this PC (`RTX 4050 6 GB` / `Ryzen 7 7840HS` / `16 GB RAM`) plus exact `llama.cpp`, Win32/WinRT, Audio, and Android 14–16 API mechanics.

---

## Live Before vs. After Proof (Measured on This PC)

| Bottleneck Component | Naive Baseline (Measured) | Verified Solution (Measured on This PC) | Speedup / Win |
| :--- | :---: | :---: | :---: |
| **Windows UIA Tree Walk** | `468.2 ms` (`GetChildren()` COM walk) | **`26.3 ms`** on Brave / **`60.2 ms`** on Taskbar (`IUIAutomation::FindAllBuildCache` single RPC) | **17.8× faster** |
| **Image Resize (1080p → 720p)** | `25.3 ms` (Pillow CPU) | **`1.29 ms`** (`cv2.resize` OpenCV SIMD) | **19.6× faster** |
| **Pixel Change Detection** | Full-frame diff | **`0.076 ms`** (`160×90` grayscale thumbnail MAE) | Virtually free |
| **Browser/Electron Blank UIA** | Brave exposed **0 webpage DOM nodes** (only 25 chrome-bar buttons) | **Windows built-in WinRT OCR (`Windows.Media.Ocr`)** on native 1080p: **`156.0 ms`**, **115 crisp word boxes**, **0 MB download, 0 VRAM** | Solves browser/canvas blindness with zero RAM/VRAM model cost |

> [!IMPORTANT]
> **Live OCR Resolution Finding:** Testing `Windows.Media.Ocr` at `1280×720` saved only `47 ms` (`109.1 ms` vs `156.0 ms`) **but introduced OCR typos** (`"Music"` → `"Musk"`). **Engineering Rule:** Always run `Windows.Media.Ocr` on the **native 1920×1080 frame** (or native active-window crop), and send the **1280×720** OpenCV-resized frame (`1.29 ms`) to the VLM!

---

## Solution 1 — Overcoming Blank Browser UIA & Slow COM Traversals

### Root Cause
Brave/Chrome/Edge/Electron intentionally keep deep webpage accessibility trees OFF unless forced (which adds 300–800 MB RAM across tabs). Walking UIA nodes individually via Python COM causes hundreds of cross-process RPC round-trips (`468 ms`).

### Exact Implementation Recipe
1. **Isolated COM MTA Thread + Bounded `IUIAutomation2` Timeouts + Batched `FindAllBuildCache` (~26 ms):**
   * **Never call UIA from PySide6's STA UI thread** (triggers cross-process COM deadlocks) and **never accept Windows's default 20,000 ms `TransactionTimeout`** (a single hung tab or Explorer window freezes perception for 20 s!).
   * Spawn a dedicated COM **Multi-Threaded Apartment (MTA)** worker thread (`CoInitializeEx(None, COINIT_MULTITHREADED)`), load `comtypes.client.GetModule("UIAutomationCore.dll")` once, query **`IUIAutomation2`**, and immediately clamp **`put_ConnectionTimeout(250)`** and **`put_TransactionTimeout(400)`**, wrapped in a `250 ms` async circuit breaker that falls back cleanly to WGC + WinRT OCR on hung windows.
   * Build a `CreateCacheRequest()` requesting strictly 8 properties: `Name`, `ControlType`, `AutomationId`, `HelpText`, `ProcessId`, `BoundingRectangle`, `IsEnabled`, `IsOffscreen`, `IsPassword` (plus `Invoke`/`Value`/`Scroll` pattern availability), hard-excluding `ProcessId == os.getpid()`.
   * Filter server-side with `CreateAndCondition(OrCondition(InteractiveControlTypes), IsOffscreen == False)` and call `root.FindAllBuildCache(TreeScope_Descendants, cond, cache_req)`.
   * Read **only** `CachedName`, `CachedAutomationId`, `CachedBoundingRectangle`, `CachedIsPassword` (zero extra COM round-trips!).
2. **Automatic WinRT OCR Fusion (`Windows.Media.Ocr`):**
   * Whenever the active window is a browser/Electron/canvas app (or UIA returns `< 15` nodes inside the client area), run `OcrEngine.try_create_from_user_profile_languages()` asynchronously on the **native 1080p** BGRA buffer (`SoftwareBitmap.copy_from_buffer` + `recognize_async`) in parallel with image resize!
   * Deduplicate OCR word/line boxes against UIA rects so the Brain receives a unified numbered element table (`#1..#N` from UIA + `@1..@M` from OCR clickable text!).
3. **Optional `windows-capture` Per-Window WGC (`HWND`):**
   * Use `WindowsCapture(window_hwnd=fg_hwnd, cursor_capture=True, draw_border=False, minimum_update_interval=0)` + `SetWindowDisplayAffinity(hud_hwnd, WDA_EXCLUDEFROMCAPTURE)` so our HUD is invisible to capture and capture targets only the active window.

---

## Solution 2 — Overcoming "Dense Desktop Collapse" on 2B–4B VLMs (`ZoomClick`)

### Research Basis
From **ZoomClick** (*"Zoom in, Click out: Unlocking and Evaluating the Potential of Zooming for GUI Grounding"*, ScreenSpot-Pro): training-free iterative zooming lifts compact 2B–7B VLMs dramatically on dense high-resolution desktops using four tunable parameters: **Pre-zoom**, **Depth ($D$)**, **Shrink Ratio**, and **Minimal Crop Size**.

### Exact 3-Tier Grounding Hierarchy in AutoControl
Never make a 2B/4B VLM guess raw pixel coordinates on a full 1080p screen when a deterministic target exists:

1. **Tier 1 (Zero Vision Drift — ~30 ms):** Target is in batched UIA (`click #14`) or WinRT OCR (`click @22`) → click exact bounding-box center deterministically.
2. **Tier 2 (Active-Window Frame):** For icon-only controls (no text, no UIA), capture **only the active `HWND`** (typically 1.5×–2× higher effective pixel density than full desktop) and let System 1 emit normalized `(x, y)` on the active window.
3. **Tier 3 (Training-Free `ZoomClick` 1-Step Refinement, Depth $D = 1$):**
   * Triggered automatically when the model emits `zoom <x> <y>` (or when System 1 confidence/target density indicates a tiny toolbar/tab icon `< 32×32 px`).
   * Crop a **native-resolution 1:1 `384×384` px** patch (`crop_w = min(384, cap_w)`, `crop_h = min(384, cap_h)`, sliced in window-local `(crop_l - cap_left, crop_t - cap_top)` coordinates!) centered on `(x, y)` from the detached 1080p frame buffer.
   * Re-query System 1 on just that crop (~196 visual tokens → **<150 ms** prefill!) and project the refined local coordinate `(x_local, y_local)` back into global physical screen space via `(crop_w - 1)` and `(crop_h - 1)`:
     $$X_{\text{global}} = X_{\text{crop\_left}} + \text{round}\!\left(\frac{x_{\text{local}}}{1000} \cdot (W_{\text{crop}} - 1)\right), \quad Y_{\text{global}} = Y_{\text{crop\_top}} + \text{round}\!\left(\frac{y_{\text{local}}}{1000} \cdot (H_{\text{crop}} - 1)\right)$$

---

## Solution 3 — Overcoming KV-Cache Invalidation, Hybrid State Drift & Silent Truncation (`llama-server` + `Qwen3.5`)

### Why `llama-server` Beats Ollama for AutoControl's Core Engine
Both work through the same OpenAI-compatible HTTP client, **but `llama-server` gives us exact control over every bottleneck we uncovered**:
1. **Hybrid Gated DeltaNet State Checkpointing & Parity Gate:** `Qwen3.5` mixes sparse full-attention layers (KV cache) with linear-attention **Gated DeltaNet** layers (`llama_memory_recurrent` fixed-size recurrent state). Recent `llama.cpp` releases checkpoint and restore **both** KV blocks and recurrent state slots when `--cache-prompt` is enabled on a single pinned slot (`id_slot: 0`). Because early hybrid builds had subtle recurrent-state drift bugs (dropped digits / silent re-prefill), **Slice 0 runs an automated Prefix-Cache Determinism Test** asserting both high `cached_tokens` reuse on Segments 1–2 AND output parity against a cold uncached pass.
2. **Per-Step Dynamic GBNF Constrained Decoding (`MALVA` #2 & #6 = 0%):**
   * On every **System 1 (`enable_thinking: false`)** request, pass a compact dynamically generated **GBNF `grammar`** containing only valid DSL verbs and the exact currently observed `#1..#N` UIA / `@1..@M` OCR indices. Token-level masking makes markdown-fence noise, invalid syntax, and out-of-range element ID hallucinations mathematically unrepresentable!
3. **KV-Cache Quantization + High-Precision Vision Projector:**
   * Quantize attention K/V cache to 8-bit (`-ctk q8_0 -ctv q8_0 -fa on`), cutting KV-cache VRAM in half with negligible accuracy impact.
   * Keep the vision projector crisp (`--mmproj mmproj-BF16.gguf` or `Q8_0`, ~675 MB) so tiny UI text/icons never blur.
4. **Hard System 1 / System 2 Thinking Budget Control:**
   * System 1 calls pass `chat_template_kwargs: {"enable_thinking": false}` + dynamic GBNF grammar (zero `<think>` tokens → immediate line-by-line valid DSL streaming!).
   * System 2 verification calls pass `enable_thinking: true` with **`--reasoning-budget 256`** and `--reasoning-budget-message "... finishing check."`, making infinite reasoning loops mathematically impossible!
5. **Localhost Security Built In:**
   * `--host 127.0.0.1 --port 8081 --api-key <256-bit-random-per-boot-token>` blocks browser CSRF and DNS rebinding (`CVE-2024-28224` / `CVE-2025-66414`).

### Exact Recommended `llama-server` Launch Command (RTX 4050 6 GB)
```powershell
D:\Models\AutoControl\bin\cuda\llama-server.exe `
  -m D:\Models\AutoControl\weights\Qwen3.5-4B-Q4_K_M.gguf `
  --mmproj D:\Models\AutoControl\weights\mmproj-Qwen3.5-4B-BF16.gguf `
  --host 127.0.0.1 --port 8081 --api-key $env:AUTOCONTROL_TOKEN `
  -ngl 99 -fa on -c 8192 -np 1 --no-mlock `
  -ctk q8_0 -ctv q8_0 `
  --cache-prompt --jinja `
  --reasoning-budget 256 `
  --reasoning-budget-message "... budget reached, output final command."
```
*(Unpack both `llama-b*-bin-win-cuda-12.4-x64.zip` and `cudart-llama-bin-win-cuda-12.4-x64.zip` into `bin\cuda\`, and `llama-b*-bin-win-cpu-x64.zip` into `bin\cpu\` so `ggml_backend_load_all()` never loads `ggml-cuda.dll` on battery! Quiet Mode / `<4.8 GB` VRAM swaps weights to `Qwen3.5-2B-Q4_K_M.gguf`; Battery Mode skips NVML and launches `D:\Models\AutoControl\bin\cpu\llama-server.exe -m D:\Models\AutoControl\weights\Qwen3.5-0.8B-Q4_K_M.gguf -t 6 -fa on -c 8192 -np 1 -ctk q8_0 -ctv q8_0 --no-mlock --cache-prompt --jinja --reasoning-budget 256` so the RTX 4050 stays continuously in `0 W` `D3cold`!)*

### Strict Cache-Preserving Prompt Layout (Zero Prefix Thrash)
* **Never put timestamps or mutating ledgers in the prefix!**
* **Segment 1 (Immutable Static Prefix):** System rules + compact DSL syntax (100% cache hit every turn!).
* **Segment 2 (Immutable Task Trunk):** Original clean user goal + clean capability bounds (cache hit across the whole task!).
* **Segment 3 (Epoch-Batched Action Log):** Append-only text summaries of completed steps (`~35 tokens/step`). Only strip/rebuild once per **8–10 turns** (an "epoch") rather than mutating Turn 2 on every single step!
* **Segment 4 (Volatile Suffix — ALWAYS Last):** Current `AuthLedger` state + live UIA/OCR table + current downscaled frame (`1280×720`) + client-side hard token check (`total_tokens <= num_ctx - 512`) so silent truncation **never** happens!

---

## Solution 4 — Overcoming the 2.5 GB Free RAM Crunch, Shared GPU Spill & Thermal-Acoustic Physics

### Three Critical Windows Memory & Power/Acoustic Traps
1. **NVIDIA WDDM Shared GPU Memory Spill:** By default, if `llama-server` exceeds your 5.42 GB free dedicated VRAM by even 100 MB, Windows silently spills tensors across PCIe into your **2.5 GB free System RAM**—causing 15× slowdown and OOM crashes.
   * **Fix 1 (One-Time Driver Setting):** Open **NVIDIA Control Panel → Manage 3D Settings → Program Settings → add `llama-server.exe` (or `ollama.exe`) → `CUDA - Sysmem Fallback Policy` → `Prefer No Sysmem Fallback`**. Now over-allocation fails fast cleanly instead of freezing Windows!
   * **Fix 2 (Live `pynvml` + `GetSystemPowerStatus` Watchdog & Battery `D3cold` Preservation):** Before loading/switching models, query `nvmlDeviceGetMemoryInfo().free` and AC power state:
     * **AC Power + `free_vram >= 4,800 MB`** → allow **`Qwen3.5-4B`** (`-c 8192`) on RTX 4050 CUDA.
     * **AC Power + Quiet Mode OR `2,600 <= free_vram < 4,800 MB`** → auto-select **`Qwen3.5-2B`** (`-c 8192`, ~2.4 GB VRAM, ~half the memory-bandwidth heat/energy per token!).
     * **Battery Power (Preserve `0 W` `D3cold` on RTX 4050!):** Check Win32 `GetSystemPowerStatus()` **before** querying NVML (`nvmlDeviceGetMemoryInfo()` wakes the PCIe bus!). Default on battery to **`bin\cpu\llama-server.exe`** (isolated directory with zero `ggml-cuda.dll`!) running **`Qwen3.5-0.8B` text-only** (~0.7 GB RAM, Ryzen 7 7840HS CPU AVX-512 `-t 6`, ~60–90+ tok/s) over batched UIA + WinRT OCR, keeping the RTX 4050 continuously asleep at `0 W` unless the user explicitly enables *Battery Visual Boost*.
     * **`free_vram < 2,600 MB` (e.g., user launched a game)** → pause VLM & switch to **UIA-only / Guide standby** without touching VRAM!
2. **The Coupled Thermal-Acoustic Feedback Loop (Fan Roar Kills Internal Mic SNR):**
   * Running sustained 80–100 W GPU bursts ramps laptop fans to 45–52 dBA within ~15 seconds—directly beside the pinned internal microphone array (Solution 5), degrading `Moonshine-Tiny` accuracy right as the user speaks!
   * **Fix:** Keep routine steps on Rungs 1–3 (0 W GPU or sparse text-only bursts), offer a **Quiet / Eco Mode** preferring `Qwen3.5-2B`, and track `Joules / task` alongside latency.
3. **`--no-mmap` vs `mmap` on Tight System RAM (16 GB Host / 2.5 GB Free):**
   * On **Windows with `-ngl 99` (100% GPU offload)** and tight 2.5 GB free RAM, avoid `--no-mmap` if it causes a full-file RAM buffer spike during load; keep standard `mmap` (with `--no-mlock`) so Windows can release clean file-backed pages immediately after CUDA copies tensors into VRAM—and verify exact Task Manager Working Set in our benchmark!
   * Keep AutoControl's entire host daemon (`Python` + `sherpa-onnx Moonshine-Tiny` ~70–150 MB + `PySide6-Essentials` HUD ~60–90 MB) strictly under **~350–450 MB RAM**, zero-padding rolling STT slices to **5 fixed sample buckets** (`1s, 2s, 4s, 8s, 15s`) on the prebuilt Windows `sherpa-onnx` wheel (and `DisableMemPattern()`/`DisableCpuMemArena()` in custom Android JNI) to eliminate ONNX Runtime dynamic-shape arena growth!

---

## Solution 5 — Overcoming Bluetooth HFP Audio Destruction & Acoustic Prompt Injection

### Exact Windows Audio Pipeline Rules
1. **Default = Push-to-Talk (`Ctrl+Shift+Space`) — Mic Handle Closed When Idle:**
   * Zero open mic stream when idle → **0% acoustic prompt injection risk**, **0% Bluetooth HFP degradation**, **0% conflict with Discord/Zoom/WhatsApp calls**.
2. **Hard Device-Filtering (Prevents Bluetooth HFP Profile Switch Forever):**
   * At startup, enumerate `sounddevice.query_devices()` and **explicitly exclude** any input device whose name/hostapi matches `"Hands-Free"`, `"HFP"`, `"AG Audio"`, or Bluetooth transport.
   * Pin capture strictly to the **laptop's built-in internal mic array** (or a wired/USB mic), leaving Bluetooth headphones 100% on **Stereo A2DP Playback**!
3. **Optional Hands-Free Mode (Hardened):**
   * Gate STT behind **`openWakeWord`** (~2 MB model, ~45 MB RAM total on CPU, 80 ms chunks at 16 kHz) on the pinned internal mic.
   * Run a lightweight **WASAPI loopback energy gate / WebRTC AEC** check (`pyaudiowpatch`): if loud laptop speaker playback is active, apply AEC (or raise wake-word threshold) so YouTube/ad audio cannot self-trigger commands!
4. **Voice Model Choice:**
   * Default: **`sherpa-onnx-moonshine-tiny-en-int8`** (~26 MB on disk, ~70–150 MB RAM, ultra-low TTFT).
   * Accented / Multilingual switch: **`sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8`** (~150 MB disk, ~20 ms non-autoregressive chunk latency).

---

## Solution 6 — Overcoming Standalone Android 14–16 Bottlenecks

| Android Bottleneck | Verified Engineering Solution |
| :--- | :--- |
| **Android 14–16 `MediaProjection` per-session consent popup** | **Drop `MediaProjection` as primary capture!** Use **`AccessibilityService.takeScreenshot(Display.DEFAULT_DISPLAY, ...)`** (Android 11–16): **zero popup after initial Accessibility enablement**, silent event-driven capture (throttled strictly to on-demand ≤1 Hz), AND returns **`ERROR_TAKE_SCREENSHOT_SECURE_WINDOW`** natively on `FLAG_SECURE` screens—giving us an OS-enforced banking/password auto-pause! |
| **Mobile GPU/NPU decoding & thermal throttling (43–45°C in 2–3 min)** | 1. **Accessibility-tree-only text mode first** (`Qwen3.5-0.8B` or `2B` without vision encoder) + compiled `ExecDroid`-style AEP macros.<br>2. Use **`llama.cpp` with `GGML_CPU_KLEIDIAI=ON`** (ARM I8MM/SME2 microkernels: 14–25+ tok/s with better thermal stability than Adreno/Mali) OR **`ggml-vulkan`** (~15–30 tok/s).<br>3. Monitor Android **`PowerManager.currentThermalStatus`**: at `THERMAL_STATUS_MODERATE/SEVERE`, automatically reduce `n_threads` to efficiency cores and pause speculative steps.<br>4. Use `use_mmap = true`, `use_mlock = false`, `n_ctx = 4096`, and call `nativeUnloadModel()` on `90 s` idle to keep Android `lmkd` happy. |
| **ONNX STT memory creep on Android** | Enable `sess_opts.DisableMemPattern()` and `sess_opts.DisableCpuMemArena()` in `sherpa-onnx` Android JNI so repeated voice sessions stay pinned at ~80–120 MB instead of creeping to 1 GB+. |
| **OEM Background Killers (Samsung/Xiaomi/OnePlus)** | Dedicated onboarding wizard checking `PowerManager.isIgnoringBatteryOptimizations()` and deep-linking to OEM battery exemption + Restricted Settings (`App Info → ⋮ → Allow restricted settings`). |
| **Optional Zero-Cloud Home LAN Superpower (Phase 2.5)** | When on home Wi-Fi / private Tailscale mesh, Android client connects to an opt-in **mTLS / Bearer-authenticated proxy inside `CoreHostProc`** (while `llama-server` stays bound strictly to `127.0.0.1:8081`) → 5× faster `Qwen3.5-4B` inference with ~0% phone thermal drain; seamlessly falls back to on-device `llama.cpp` when leaving home! |

---

## Solution 7 — Overcoming Windows Input, Silent Hook Death, AV Heuristics & Dynamic UI Edge Cases

1. **GIL-Free Kill-Switch via `WM_INPUT` Raw Input + `RegisterHotKey` (Eliminates Silent `WH_KEYBOARD_LL` Unhooking):**
   * Running `WH_KEYBOARD_LL` / `WH_MOUSE_LL` in Python risks Windows silently unhooking the callback after `LowLevelHooksTimeout` (~300–1000 ms) during any GIL/GC pause—and triggers Defender keylogger heuristics.
   * Instead, run a lightweight, GIL-free **Windows Raw Input (`WM_INPUT` with `RIDEV_INPUTSINK` on an `HWND_MESSAGE` window) + `RegisterHotKey` + `100 Hz` `GetCursorPos()`** watchdog (`win32_watchdog.py`). It is asynchronous (never freezes system input, never silently unhooked), uses 128-byte cache-line-split `WatchdogShm` single-writer counters `(watchdog_epoch, core_epoch)` + `dwExtraInfo = 0x0A070C72` provenance + Precision-Touchpad-safe `> 60 px` cursor drift when `armed_state == 1`, and signals Win32 `HaltEvent` (`< 15 ms` P99).
2. **Guaranteed No Stuck Modifier Keys on Abort:**
   * Every abort path (`Esc×2`, hardware mouse displacement > 60 px, voice `"stop"`, TOCTOU `HWND` mismatch) immediately calls a single atomic `release_all_modifiers()` helper sending `KEYEVENTF_KEYUP` for `VK_LCONTROL`, `VK_RCONTROL`, `VK_LMENU`, `VK_RMENU`, `VK_LSHIFT`, `VK_RSHIFT`, `VK_LWIN`, `VK_RWIN`.
3. **Layout-Independent Text Injection & Unicode Fallback:**
   * Use UIA `ValuePattern.SetValue` first; fall back to Win32 `SendInput` with `KEYEVENTF_UNICODE` (never touches system clipboard, immune to non-US keyboard layouts; verify non-Latin/surrogate-pair behavior per app).
4. **Hover & Virtualized List Handling:**
   * Support explicit `hover <x> <y>` / `hover #<id>` in the DSL (both for menus/tooltips and for revealing tooltips on unlabeled icon-only buttons before confirming!) and instruct System 2 to issue bounded `scroll` + re-observe passes (max 3 scrolls) when searching lists (Excel, Explorer, Discord, Android `RecyclerView`) before concluding an item is absent.
5. **Anti-Cheat, Fullscreen Games & AV/EDR Packaging:**
   * Auto-suspend capture, Raw Input watchers, and `llama-server` whenever `SHQueryUserNotificationState == QUNS_RUNNING_D3D_FULL_SCREEN` or kernel anti-cheat services (`vgk`, `EasyAntiCheat`, `BEDaisy`) / denylisted game executables are active.
   * Avoid unsigned `PyInstaller` bundles (heavy Defender heuristic triggers when combined with `SendInput` + screen capture); prefer **Nuitka** native compilation + Authenticode signing for any distributed builds.

---

## Solution 8 — 3-Tier Evaluation, Conformal Calibration & Flight Recorder

Built into `tests/bench/` (`tests/unit/`, `tests/replay/`, `tests/security/`) from Milestone 1.1 onward (eliminating small-sample noise and Goodhart overfitting on toy apps; authoritative layout in [11-system-and-subsystem-design.md](./11-system-and-subsystem-design.md)):
* **Tier A — Fast CI Smoke & Latency Regression (10 tasks):** Notepad, Calculator, sandboxed File Explorer, local static HTML (WinRT OCR + Brave chrome UIA), tiny-icon zoom test. Runs on every commit to guard P50/P95/P99 latency, VRAM, RAM, and KV-cache parity.
* **Tier B — Stratified Real-World Benchmark (40–50 tasks):** Covers Win32, Electron (VS Code/Discord), dynamic Brave React SPAs, File Explorer batch ops, PDFs, Office, and multi-app handoffs—scored with **paired McNemar's test & 95% bootstrap CIs** so `H1`–`H4` ablations are statistically valid.
* **Tier C — Perturbation, Calibration & Security Suite (20 tasks):** DPI flips (`100%`/`125%`/`150%`), window resizes, dark/light themes, sudden toast popups, slow loads, and `T1`–`T12` attacks from [05-safety-and-security.md](./05-safety-and-security.md).
* **Split Conformal Click Calibration (Collected in Slice 2 Guide Mode):** Fit temperature scaling + conformal quantile $\hat{q}_{1-\alpha}$ over ~200 labeled real-app clicks before trusting 4-bit `logprobs` as a `ZoomClick` or confirmation trigger.
* **Event-Sourced Ring-Buffer Flight Recorder & Offline Replay Simulator:** Records redacted UIA/OCR snapshots, prompt hashes, `logprobs`, Policy Shield decisions, and `SendInput` payloads in memory (flushed on error/opt-in) so real failures replay deterministically offline in milliseconds.
* **Structured Per-Step JSONL Telemetry:** Logs `capture_ms`, `resize_ms`, `uia_ms`, `ocr_ms`, `prefill_ms`, `decode_ms`, `shield_ms`, `total_ms` (P50/P95/P99), `vram_used_mb`, `ram_rss_mb`, `gpu_watts_joules`, `kv_cache_hit`, and `pass/fail`.
