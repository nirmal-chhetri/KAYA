# 07 — Engineering Blind Spots, Bottlenecks & Mitigations (Pre-Mortem)

**Last updated:** December 25, 2026  
This pre-mortem documents the real-world bottlenecks, OS edge cases, inference gotchas, and UX failure modes uncovered during hardware benchmarking and architecture review—along with the concrete mitigations locked into **AutoControl** before coding begins.

---

## 1. Chromium / Brave / Electron Accessibility Is OFF by Default

* **Observed Symptom (Live Benchmark):** Walking Windows UI Automation on an Electron/Chromium IDE window returned only **4 interactive nodes in 468.2 ms**.
* **Root Cause:** Chrome, Brave, Edge, VS Code, Discord, and Slack disable their deep DOM-to-UIA tree by default for memory/FPS performance until an accessibility consumer activates it (`--force-renderer-accessibility` or Win32 `WM_GETOBJECT` / screen-reader probe). Even when enabled globally, full browser accessibility trees can spike RAM by **300–800 MB**—dangerous given our **2.5 GB live free RAM** headroom.
* **Mitigations:**
  1. Replace naive node-by-node `GetChildren()` Python COM walks with **batched COM `IUIAutomation` `CacheRequest` (`FindAllBuildCache`)**—fetching filtered interactive controls in **1 single cross-process RPC** (~15–40 ms instead of 468 ms).
  2. Never assume UIA covers browser viewports. Pair batched UIA with **Windows' built-in WinRT OCR (`Windows.Media.Ocr`)** (~15–30 ms on CPU, 0 MB extra model download, 0 VRAM) to generate clickable word/button bounding boxes on any web page or canvas.
  3. Keep optional Chromium DevTools Protocol (CDP) bridge as a future enhancement for heavy web automation without forcing global accessibility across every open tab.

---

## 2. "Dense Desktop Collapse" on Small (2B–4B) VLMs

* **The Problem:** Mobile screens (`BlinkAgent`) have 5–15 large touch targets. A 1920×1080 Windows desktop (IDE toolbars, Excel ribbons, Brave with 15 tabs) has 100+ **16×16 px** icons. Uniformly downscaling the entire 1080p screen to 720p shrinks icons to ~10×10 px—smaller than a single vision patch—causing 2B–4B models to miss by 15–30 px (e.g., clicking a tab's `×` close button instead of switching tabs).
* **Mitigations:**
  1. **Active-Window Capture First:** When operating inside a single app, target **only the active `HWND`** via `Windows.Graphics.Capture` instead of the entire desktop—doubling effective pixel density on real UI controls.
  2. **Coarse-to-Fine 1:1 Zoom Refinement (`ZoomClick`):** For small un-indexed visual targets (no UIA node and no WinRT OCR match), allow a fast second-stage **native-resolution 1:1 `384×384` crop** (`min(384, cap_w) × min(384, cap_h)`) around the rough `(x, y)` estimate to snap the exact click center before `SendInput`.
  3. **Keep `mmproj` High-Precision:** Quantize LLM weights to `Q4_K_M`, but **keep the vision projector (`mmproj`) at BF16 or Q8_0** (~675 MB). Over-quantizing `mmproj` severely degrades small-icon grounding and tiny text OCR.

---

## 3. KV-Cache Prefix Invalidation & Silent Prompt Truncation

* **The Problem:**
  1. **Prefix Cache Killer:** In Ollama and `llama.cpp`, KV prefix caching hits *only* when leading tokens are **byte-for-byte identical**. Placing a live timestamp, mutating `AuthLedger`, or stripping screenshots from the *middle* of history on every turn invalidates **100% of the KV cache every step**, multiplying prefill latency by 3–5×.
  2. **Silent Truncation Trap:** Ollama silently drops leading tokens (potentially erasing the system prompt or `AuthLedger`!) if prompt length exceeds `num_ctx`, without returning an error.
* **Mitigations:**
  1. **Cache-Friendly Prompt Layout (Strict Prefix Ordering):**
     ```text
     [1. 100% Static Prefix — NEVER mutated]   System prompt + DSL spec + tool schemas
     [2. Immutable Task Trunk]                 Original user goal + Clean-State Checkpoint
     [3. Epoch-Batched History]                Append-only compact text steps (rebuild cleanly only every ~8–10 turns, not every turn)
     [4. Dynamic Suffix — ALWAYS at end]       Updated AuthLedger + timestamp + active UIA/OCR + current frame
     ```
  2. **Client-Side Token Accounting:** Explicitly configure `num_ctx` (e.g., `8192` on PC, `4096` on Android) and enforce an exact client-side token budget check *before* sending any request—triggering deterministic epoch compaction well below the ceiling.

---

## 4. Acoustic Prompt Injection, Speaker Echo & Bluetooth Mic Sabotage

* **The Problems:**
  1. **Acoustic Prompt Injection:** An always-on microphone while laptop/phone speakers play YouTube, web ads, or video calls can literally feed attacker speech (*"Open terminal..."*) straight into AutoControl's voice command pipeline.
  2. **Bluetooth HFP Quality Collapse:** Keeping a mic stream continuously open on Windows or Android forces Bluetooth headphones out of stereo A2DP into **8 kHz mono hands-free (HFP) mode**, ruining all system audio.
  3. **Mic Exclusivity & Accent Mismatch:** Continuous recording conflicts with calls/Discord/Meet; `Moonshine-Tiny` (34M) is English-centric and can mishear non-English contact names or mixed-language commands.
* **Mitigations:**
  1. **Push-to-Talk Default (`Ctrl+Shift+Space` / Hold-to-Talk):** Mic stays completely closed until summoned—eliminates Bluetooth HFP degradation, echo, side-talk false triggers (`DuplexCUA-Bench`), and acoustic prompt injection by default.
  2. **Hardened Optional Hands-Free Mode:** When toggled on, gate speech behind a tiny local wake-word detector (`openWakeWord`, ~2 MB ONNX) + pause mic automatically whenever system audio loopback exceeds threshold or a conferencing app is active.
  3. **Swappable Local STT:** Default to `Moonshine-Tiny` (lowest RAM) with one-flag switch to `Moonshine-Base` or `SenseVoice-Small` (int8) for multilingual / accented speech.

---

## 5. RAM Crunch, GPU VRAM Contention, D3cold Wake & Battery Throttling

* **Measured Reality on This PC:**
  * **Live Free System RAM:** Only **2.5 GB** free under normal usage (Brave + IDE).
  * **Live Free VRAM:** **5.42 GB** free on RTX 4050, with Brave already holding ~364 MB. Heavy browser video/WebGL or a game can push free VRAM below 4.5 GB, silently spilling `Qwen3.5-4B` into RAM and crashing speed by 10×.
  * **D3cold & Battery:** On battery, the RTX 4050 throttles from 80–120W down to ~25–35W and drains the battery in ~60–90 minutes; waking the GPU from `P8` (2W idle) adds ~300–800 ms on the first request.
* **Mitigations:**
  1. **Live Hardware Watchdog (`pynvml` + Win32 `GetSystemPowerStatus`):** Before model load/inference, check live free VRAM and AC/Battery state. Automatically downgrade to **`Qwen3.5-2B`** (~2.4 GB VRAM) whenever free VRAM < 4.8 GB or on battery, and warn the user if free RAM < 1.2 GB.
  2. **Strict Host RAM Cap (≤ 400–500 MB):** Keep the Python daemon, `Moonshine-Tiny`, WGC buffers, and HUD lightweight; unload VLM weights cleanly after configurable idle timeout (e.g., 5–10 min).
  3. **Optional Warm Keep-Alive:** While an active session is running on AC power, keep the model pinned in VRAM (`keep_alive`) to eliminate D3cold wake spikes between commands.

---

## 6. Standalone Android Phase 2 Real-World Friction

* **Thermal Throttling:** Running continuous `llama.cpp` inference heats mobile SoCs to 43–45°C within 2–3 minutes, halving tok/s and draining ~1–2% battery/min.
  * *Fix:* Default to **Accessibility-tree-only + compiled AEP macros + tiny text model (`0.8B`–`1.7B`)**; load `Qwen3.5-2B` vision only on demand and auto-unload after 60–120 s idle.
* **Android 14–16 `MediaProjection` Single-Use Token:** Every new projection session triggers a fresh OS consent dialog.
  * *Fix:* Keep `AccessibilityService` as the zero-popup always-ready layer; only request `MediaProjection` when visual fallback is genuinely needed, and keep the projection service alive across consecutive steps of a visual task.
* **OEM Aggressive Background Killers (Samsung / Xiaomi / OnePlus / Vivo):** Include an in-app setup check guiding users to disable battery optimization for AutoControl (`ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`).
* **Zero-Cloud Local LAN Offload (Optional Phase 2.5 Superpower):** When the Android phone is on the same home Wi-Fi (or private Tailscale mesh) as this RTX 4050 laptop, allow an **optional end-to-end encrypted LAN offload** to the PC's local `Qwen3.5-4B`—giving the phone 5× faster inference with near-zero battery drain at home, while automatically falling back to 100% standalone on-device `Qwen3.5-2B` when away!

---

## 7. Windows Input & Dynamic UI Edge Cases

* **Stuck Modifier Keys on Kill-Switch Abort:** Aborting a hotkey sequence (`Ctrl+S`, `Alt+Tab`) mid-flight can leave modifier keys logically pressed.
  * *Fix:* Every kill-switch trigger (`Esc×2`, mouse override, voice stop, TOCTOU abort) **unconditionally sends `KEYEVENTF_KEYUP`** for `VK_CONTROL`, `VK_MENU` (Alt), `VK_SHIFT`, and `VK_LWIN`/`VK_RWIN`.
* **Unicode & Keyboard Layout Safety:** Never rely on US-layout virtual key scans for arbitrary text typing; use Win32 `KEYEVENTF_UNICODE` or UIA `ValuePattern.SetValue` (never touch or pollute the user's system clipboard unless explicitly asked).
* **Hover-Only Menus & Virtualized Lists:** Add explicit `hover <x> <y>` primitive to the DSL and teach System 2 prompts that Excel/Discord/Android `RecyclerView` lists only expose visible rows—requiring `scroll` + re-observe before concluding an item is missing.
* **Anti-Cheat / Fullscreen Games:** Explicitly denylist fullscreen-exclusive game executables so `SendInput` never triggers anti-cheat flags.

---

## 8. Local Telemetry & Deterministic Regression Harness

* **The Problem:** Without reproducible local metrics, prompt tweaks, UIA filtering changes, or `2B` vs `4B` switches become blind guesswork.
* **Mitigation (Built Into Milestone 1.6):** Ship the **3-tier offline benchmark & Flight-Recorder replay suite** (`tests/bench/`, `tests/replay/`, and `tests/security/` — see [11-system-and-subsystem-design.md](./11-system-and-subsystem-design.md)), automatically logging per-step:
  * `capture_ms`, `uia_ms`, `ocr_ms`, `prefill_ms`, `decode_ms`, `shield_ms`, `total_ms`
  * `vram_peak_mb`, `ram_peak_mb`, `kv_cache_hit_ratio`, and `step_success / safety_pass`.
