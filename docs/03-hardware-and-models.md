# 03 — Hardware Profiling & Local Model Selection (Zero-API)

Because AutoControl uses **zero external cloud APIs**, every component—vision-language reasoning, speech recognition, screen capture, UI-tree inspection, and safety checking—must fit comfortably within our **measured local hardware budgets**.

---

## 1. Target Hardware Profiles

### A. Windows PC (Live-Benchmarked on This Machine — Dec 25, 2026)
| Resource | Live Measured Spec & Benchmark | Architectural Impact |
| :--- | :--- | :--- |
| **Discrete GPU** | NVIDIA GeForce RTX 4050 Laptop (**6,141 MiB total · 5,550 MiB / 5.42 GB free live**; **80W base / 120W max TGP**, 3105 MHz boost, 8001 MHz GDDR6, PCIe 4.0 ×8, 36°C idle) | **Full-wattage RTX 4050!** Because Windows desktop runs on the Radeon 780M iGPU, **5.42 GB VRAM is free live**. Easily fits `Qwen3.5-2B` (~2.4 GB) or `Qwen3.5-4B` (~4.2–4.5 GB at `num_ctx ≤ 8K`) with **100% GPU offload**. |
| **Integrated GPU** | AMD Radeon 780M (512 MB dedicated + shared) | Handles Windows DWM compositing & overlay rendering, keeping the RTX 4050 free. |
| **CPU** | AMD Ryzen 7 7840HS (**8C / 16T**, 8 MB L2, 16 MB L3, AVX-512) | Runs streaming STT (`Moonshine-Tiny` ONNX), UIA extraction, and pixel-diffing (`0.076 ms`) purely on CPU. |
| **System RAM** | **15.29 GB DDR5-5600** (2 × 8 GB Dual-Channel) · **~2.5 GB free live** under normal desktop workload | **Tightest host constraint!** Model MUST stay 100% in VRAM (zero CPU spill), and AutoControl's host process + `Moonshine-Tiny` + HUD must stay **≤ 400–500 MB RAM**. |
| **Display & DPI** | **1920 × 1080 physical** @ **125% DPI scaling** (`1536 × 864` logical) | Must call `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)` at startup or all Win32 clicks miss by 25%. |
| **Storage** | **Samsung PM9C1a 1 TB PCIe Gen4 NVMe** (`D:` measured **946 MB/s write**, **2,170+ MB/s read**; 237 GB free) | Cold-loading a 2–3.5 GB quantized GGUF model from `D:` takes **~1–2 seconds**. |
| **Capture & UIA Live Micro-Benchmark** | GDI `mss` 1080p: **33.3 ms** · Pillow CPU resize→720p: **25.3 ms** · Pixel-diff (160×90): **0.076 ms** · Naive Python UIA `GetChildren()` walk on Electron IDE: **468.2 ms** | Proves two key optimizations: (1) use **`Windows.Graphics.Capture`** + fast resize instead of `mss`+Pillow (~58 ms → <10 ms), and (2) use **COM `IUIAutomation` `CacheRequest` / `FindAllBuildCache()`** (1 batched RPC instead of per-node `GetChildren()`) to cut Electron UIA extraction from ~468 ms down to ~15–40 ms! |
| **Installed Tools** | `uv`, `python 3.14`, `node`, `ffmpeg` *(Ollama / llama-server not yet installed)* | Use `uv` with **Python 3.12** in `.venv` for prebuilt native wheels. |

### B. Target Android Phone (Phase 2 — Standalone On-Device)
* **Typical modern Android phone (8–12 GB RAM, Snapdragon 8 Gen 2/3/Elite or Dimensity 8300/9300+):**
  * Android's Low Memory Killer (LMK) terminates background/overlay apps that grab >3–4 GB of RAM on 8 GB phones or >5 GB on 12 GB phones.
  * **Hard memory budget:** Total model + runtime RAM should stay **≤ 2.2 GB** (for 8 GB devices) or **≤ 3.5 GB** (for 12 GB+ devices).
  * **Hard latency budget (`BlinkAgent` empirical finding):** Mobile NPUs accelerate prefill dramatically (up to 39×), but **decoding is memory-bandwidth bound (~1.14×–1.51× over CPU)**. Minimizing output tokens is the #1 lever on Android.

---

## 2. Local Vision-Language & GUI Models Comparison (Dec 2026)

| Model | Params | Quant | Approx. VRAM / RAM (incl. `mmproj` + 4K–8K ctx) | Strengths | Fit for RTX 4050 (6 GB) | Fit for Standalone Android |
| :--- | :---: | :---: | :---: | :--- | :---: | :---: |
| **`Qwen3.5-4B`** *(Recommended Default — PC)* | 4B | Q4_K_M | **~3.4–4.4 GB** | Early-fusion native VLM; **hybrid Gated DeltaNet** (tiny KV cache, 262K max ctx); **native Thinking ON/OFF toggle** on same weights (perfect for MiniSkydive System 1/2!). | **Excellent** (100% GPU) | Tight (12 GB+ RAM phones only) |
| **`Qwen3.5-2B`** *(Recommended Fastest — PC & Phone)* | 2B | Q4_K_M | **~1.8–2.4 GB** | Same hybrid Gated DeltaNet + early-fusion VLM + Thinking ON/OFF toggle; proven on-device in `MobileGrail` (4-bit on Snapdragon 8 Elite). | **Blazing fast** (100% GPU, >100 tok/s) | **Excellent** (primary phone VLM) |
| **`Qwen3-VL-4B-Instruct`** | 4B | Q4_K_M | **~3.8–5.0 GB** | Strong 2D GUI grounding & OCR; mature Ollama / llama.cpp support. Slightly larger KV cache than Qwen3.5 hybrid attention. | **Good** (keep `num_ctx ≤ 8192`) | Tight |
| **`UI-TARS-2B-SFT`** | 2B | Q4_K_M | **~2.5–3.5 GB** (up to 5 GB w/ large ctx) | Purpose-built GUI grounding specialist trained via multi-turn RL on desktop + mobile trajectories. | **Good** (specialist fallback) | **Good** (2–4 s/step if constrained) |
| **`UI-TARS-1.5-7B` / `7B`** | 7B | Q4_K_M | **~5.5–7.5 GB** | Higher raw visual accuracy, but `mmproj` + KV cache spill out of 6 GB VRAM → severe PCIe bottleneck. | **Poor** (spills to RAM) | **No** (OOM) |
| **`Qwen3.5-0.8B` / `Qwen3-1.7B` (Text-only)** | 0.8B–1.7B | Q4_K_M | **~0.7–1.3 GB** | Ultra-fast Accessibility-tree / CLI / AEP workflow routing when screenshots aren't needed! | **Instant** (sub-150 ms) | **Ideal fast tier** (8 GB RAM phones) |

### Why `Qwen3.5-4B` (PC) + `Qwen3.5-2B` (PC Fast / Android) Wins
1. **Single-model System 1 / System 2 (`MiniSkydive` pattern):** Because `Qwen3.5` natively supports toggling thinking mode off (`System 1`: immediate compact action burst) and on (`System 2`: post-action verification/planning), we don't need to load two separate models into 6 GB of VRAM!
2. **Gated DeltaNet KV-cache efficiency:** Continuous desktop interaction accumulates turns quickly. Hybrid linear/full attention keeps KV-cache growth far smaller than standard Transformer VLMs, leaving room in 6 GB VRAM without swapping.
3. **Cross-platform model family:** Using `Qwen3.5-4B` on Windows and `Qwen3.5-2B` (or `0.8B` text-only for Accessibility-only fast path) on Android means **one prompt format, one action DSL, and one parser** across both devices.

---

## 3. Local Inference Engine Trade-Offs

| Runtime | Platform | Pros | Cons | Verdict |
| :--- | :--- | :--- | :--- | :--- |
| **Ollama** | Windows | One-command model management (`ollama pull qwen3.5:4b`), auto CUDA detection, OpenAI-compatible API + native `think` toggle, easy `OLLAMA_MODELS` on `D:\`. | Less granular control over raw KV-cache prefix pinning and single-token logprobs than raw `llama-server`. | **Best starting runtime** for Windows MVP; keep HTTP client runtime-agnostic. |
| **`llama.cpp` (`llama-server`)** | Windows & Android (JNI/NDK) | Maximum speed, explicit `--cache-reuse` prefix caching, full `logprobs` (enables `localdive`-style single-forward-pass action scoring!), explicit `--mmproj`, and **the exact C++ engine we will embed on Android**. | Manual GGUF + `mmproj` file management. | **Supported via same OpenAI-compatible HTTP interface** on Windows, and primary C++ runtime on Android. |
| **LiteRT-LM / ExecuTorch QNN** | Android | Direct Qualcomm Hexagon NPU / GPU acceleration (up to 39× prefill speedup in `BlinkAgent` / `FireAnt`). | Device-specific compilation / model export pipelines (`.task` / `.pte` / QAIRT). | **Phase 2.5 optimization** on Android after `llama.cpp` Vulkan/CPU JNI MVP works universally across all Android SoCs. |

---

## 4. Local Streaming Speech-to-Text (STT) & TTS Comparison

| Engine | Params / Disk | Architecture | Latency Profile | Windows CPU | Android ARM64 | Best Use Case |
| :--- | :---: | :--- | :--- | :---: | :---: | :--- |
| **`Moonshine` (`Tiny` / `Base` via `sherpa-onnx` or `moonshine-voice`)** | **34M** (Tiny) / 123M (Base) | Edge encoder-decoder | Very low TTFT, tiny RAM footprint, clean partial streaming | **Excellent** (negligible CPU) | **Best** (ultra-low RAM, won't trigger LMK) | **Default English-first choice** for both Windows & Android. |
| **`SenseVoice-Small` (int8 via `sherpa-onnx`)** | ~220M (~150 MB INT8) | Non-autoregressive (CTC-like) | **~20 ms** parallel chunk inference (`MiniSkydive` default) | **Excellent** | Good (moderate RAM) | **Best multilingual choice** (EN/ZH/JA/KO/YUE) + audio event/emotion tags. |
| **`Zipformer` (streaming via `sherpa-onnx`)** | ~65M | Transducer (true streaming) | True frame-by-frame online streaming | Excellent | Very Good | Continuous always-on dictation (`open-skydive` default). |
| **`faster-whisper` (tiny/base int8)** | 39M–74M | Chunked Whisper | Higher structural latency (no native partials) | Good | Moderate | Avoid for real-time barge-in; better for batch transcription. |

**Voice Architecture Decision:** Standardize on **`sherpa-onnx`** (plus Silero VAD) as our unified offline speech stack—it runs the exact same C++ ONNX core on **Windows (Python)** and **Android (Kotlin AAR)** with swappable **Moonshine-Tiny** (default low-RAM English) or **SenseVoice-Small** (multilingual). For optional spoken replies, avoid speaker→mic echo by defaulting to **HUD text captions** (just like `MiniSkydive`) with optional offline **Piper / Kokoro TTS**.
