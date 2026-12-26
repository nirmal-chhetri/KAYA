# 03 — Hardware Profiling & Local Model Selection (Zero-API)

Use the [December 26 component report](./12-slice0-hardware-feasibility-results.md) for the measured configuration and [chapter 08](./08-bottleneck-solutions.md) for repeatable experiments. The Windows candidates below have different levels of evidence. Android requires independent tests.

---

## 1. Target Hardware Profiles

### A. Windows laptop · December 25 baseline and December 26 probes

| Resource | Reported configuration or sample | Engineering implication |
| :--- | :--- | :--- |
| **Discrete GPU** | NVIDIA GeForce RTX 4050 Laptop, 6,141 MiB total. December 25 sample 5,550 MiB free. December 26 idle range 5,750–5,854 MiB free, driver 610.91. Earlier reported 80 W base and 120 W maximum TGP, 3,105 MHz boost, 8,001 MHz GDDR6, PCIe 4.0 ×8, 36°C idle. | Sample the actual consumer’s GPU budget. Idle free memory changes with the desktop workload. |
| **Integrated GPU** | AMD Radeon 780M (512 MB dedicated + shared) | Verify the adapter used by each graphics client. |
| **CPU** | AMD Ryzen 7 7840HS (**8C / 16T**, 8 MB L2, 16 MB L3, AVX-512) | Check concurrent speech, UIA and inference thread counts. |
| **System RAM** | 15.29 GB DDR5-5600 (2 × 8 GB dual-channel). About 2.5 GB free on December 25 and 2.22 GB free on December 26. | Neither reading is a safe launch threshold. Check physical memory and commit headroom independently. |
| **Display & DPI** | **1920 × 1080 physical** @ **125% DPI scaling** (`1536 × 864` logical) | Use per-monitor DPI awareness v2 and test the full transform. |
| **Storage** | **Samsung PM9C1a 1 TB PCIe Gen4 NVMe** (`D:` measured **946 MB/s write**, **2,170+ MB/s read**; 237 GB free) | Measure process launch, mapping, projector initialization, warm-up and first response separately. |
| **Capture & UIA Live Micro-Benchmark** | GDI `mss` 1080p: **33.3 ms** · Pillow CPU resize→720p: **25.3 ms** · Pixel-diff (160×90): **0.076 ms** · Naive Python UIA `GetChildren()` walk on Electron IDE: **468.2 ms** | Repeat on matching targets and preserve raw timing distributions. |
| **Toolchain** | December 25 inventory included `uv`, Python 3.14, Node and FFmpeg. December 26 probes used CPython 3.12.15 and separate llama.cpp b13721 CPU and CUDA builds. | Reproduce the Windows x64 wheel-only setup with one OpenCV distribution before adopting it. |

#### What ran on December 26

| Profile | Observed on the laptop | Next decision |
|---|---|---|
| Qwen3.5-4B Q4_K_M with BF16 projector | 8.68 s startup, 53.8 tok/s steady decode, 3,873 MiB VRAM, 1,877 MiB reported free and 3,165.1 MiB server working set | Retest visual steps and system pressure together. The post-burst 67.6 W sample cannot predict sustained power. |
| Qwen3.5-0.8B Q4_K_M CPU text | 2.69 s startup, 433 tok/s prefill and 57.3 tok/s decode. 976.6 MB RSS at 8,192 positions. | Test 4,096 first. The proposed <900 MB CPU server target remains unverified. Check quality and prompt fit before reducing context. |
| Qwen3.5-2B | No model or projector appears in the reported inventory. | Keep optional until a matching pair is pinned, admitted and benchmarked. |

The two decode rates come from different models and inputs. Compare equivalent tasks, accuracy, energy and response time before selecting a default. GPU usage and free memory refer to different scopes. Do not infer a missing allocation from their sum.

### B. Target Android Phone (Phase 2 — Standalone On-Device)
Start with an 8 GB and a 12 GB device if available. Treat the previous 2.2 GB and 3.5 GB total working budgets as trial ceilings. Android [memory pressure and process importance](https://source.android.com/docs/core/perf/lmkd) determine reclamation. There is no established fixed kill threshold for this app.

Profile the host and inference service together. Record proportional set size, private memory, peak resident mappings, native allocations, image buffers and thermal status. Compare short and sustained task completion, energy per successful task and recovery after either process dies. Verify 16 KB page compatibility of all native dependencies. A mobile prefill speedup from [BlinkAgent](https://arxiv.org/abs/2612.26032) does not predict JNI decode latency.

---

## 2. Local Vision-Language & GUI Models Comparison (Dec 2026)

| Candidate | Trial profile | What could disqualify it |
|---|---|---|
| Qwen3.5-4B Q4_K_M with matching BF16 projector | AC repeat trial, 8,192 positions, one CUDA slot | GPU or host pressure, slow image processing or unreliable small-control selection |
| Qwen3.5-2B Q4_K_M with projector | AC alternative, mobile at 4K after text-only baseline | Wrong-target rate, mobile native memory, heat |
| Qwen3.5-0.8B text | CPU battery trial at 4,096 positions and separate mobile fallback | Poor policy-compatible proposals or insufficient tree coverage |
| Qwen3-VL-4B-Instruct and UI-TARS-2B-SFT | Optional visual grounding controls | Template, image adapter, artifact compatibility and memory |
| UI-TARS 7B variants | Deferred comparison | Little budget for projector and working memory on a 6 GB GPU |
| Qwen3-1.7B text | Optional comparison if 0.8B accuracy falls short | Extra resident memory and energy |

### Artifact sizes and live allocations

The [4B model configuration](https://huggingface.co/Qwen/Qwen3.5-4B/blob/main/config.json) mixes 24 linear and eight full-attention layers. Check the [2B configuration](https://huggingface.co/Qwen/Qwen3.5-2B/blob/main/config.json) independently. The models' maximum position settings do not define a usable context on these devices.

| Example GGUF repository | Q4_K_M file | BF16 projector file | Combined file bytes, approximate |
|---|---:|---:|---:|
| [4B](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/tree/main) | 2.74 GB | 676 MB | 3,416 MB |
| [2B](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/tree/main) | 1.28 GB | 671 MB | 1,951 MB |

These are rounded examples in decimal units. The 2B files alone leave 249 MB in a hypothetical 2.2 GB file budget. Mapped residency, KV cache, recurrent state, compute scratch, native libraries and speech must be measured separately. Record both exact byte sizes and hashes. Do not subtract file sizes directly from observed free VRAM.

The test inventory labels the 4B weights and projector **2,614.0 MB** and **644.3 MB**. If the original tool used MiB those values would be approximately 2.741 GB and 0.676 GB decimal. This could explain the apparent difference. Keep the reported labels until file byte counts and hashes confirm the artifacts.

**Measured constraints.** Apply the 450,000,000-byte working-set cap to the watchdog and host together, including speech, HUD and any separate non-model helpers. Measure the model server separately. The 5.20 MB watchdog reading and 294.0 MB speech peak came from separate probes. The illustrative 150.8 MB remainder in [12](./12-slice0-hardware-feasibility-results.md) cannot be treated as free capacity. Capture simultaneous samples before changing the topology.

**Earlier planning estimates.** Recomputed intervals from the supplied component estimates total 434–747 MB originally, 271–448 MB for optimized Qt without OCR and 271–513 MB with the published 0–65 MB OCR range. The corresponding native HUD range is 217–422 MB including that OCR range. The proposed active minima assumed an unlisted 40 MB OCR floor. The figures are sensitivity estimates, not measurements. A steady 440 MB in a partial build is insufficient evidence of peak compliance.

Sample simultaneous process working sets, shared pages, private commit, server host memory, total available memory and device residency during cold start, OCR, speech, capture, history saturation and profile changes. Compare Qt raster and native HUD only after isolating their incremental cost. Include the accessibility and maintenance cost of a second backend.

### Resource admission

The [offline admission check](./13-engineering-and-verification.md) evaluates independent constraints in bytes. Incremental peak means additional usage above the sampling baseline. Count an existing allocation only once.

| Constraint | Available headroom | Evidence required |
|---|---|---|
| Physical RAM | Available physical bytes | Fresh system sample, profile peak and positive reserve |
| System commit | (commit limit pages − committed pages) × page size | [System counters](https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-performance_information) from the same sample |
| Visual profile | Process GPU budget − current usage | [DXGI](https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_4/nf-dxgi1_4-idxgiadapter3-queryvideomemoryinfo) for the actual consumer, adapter and segment. The coordinator's own usage cannot substitute for the child. |

Each quantity must cover its peak plus reserve. Include all workers and the model server in system feasibility. Missing, stale, future-dated or misattributed required data blocks that profile. CPU-only profiles require no GPU query. The [reported probes](./12-slice0-hardware-feasibility-results.md) do not establish safe reserves or maximum sample age.

Separate bounded startup from model loading. Verify child-attributed telemetry before admitting expensive GPU work. If unavailable, block automatic launch of that profile. Refresh readings under load. On pressure close admission, drain optional work, unload the affected model and require sustained recovery before another attempt. A successful arithmetic check grants no system access.

---

## 3. Local Inference Engine Trade-Offs

| Runtime | Role | Necessary comparison |
|---|---|---|
| llama.cpp server | Windows reference for Slice 0 | Exact CLI, projector support, grammar, response parsing, cold/warm correctness and energy |
| llama.cpp JNI | Android candidate | Reimplement and test any required server scheduling, caching and cancellation logic |
| Ollama | Optional comparator | Require equivalent model, template, controls and measurements before substitution |
| LiteRT-LM or ExecuTorch/QNN | Device-specific research track | Verify conversion, accelerated operators and real decode cost on each device |

---

## 4. Local Streaming Speech-to-Text (STT) & TTS Comparison

| Candidate | Workload | Test |
|---|---|---|
| Moonshine-Tiny English INT8 via sherpa-onnx 2.0.4 | Reported PTT decoder probe, 1,396 ms load, 32.0 ms mean for 1–4 s buckets and 294.0 MB peak | Compare 8 s and 15 s caps for accuracy, cold start, retained memory and overlong refusals |
| Moonshine v2 | Separate offline candidate | Pin its own artifacts and wrapper. Repeat the same workload before comparing. |
| SenseVoice-Small | Alternative offline recognition | Compare languages, short commands and latency on the same recordings |
| Zipformer keyword spotter | Optional active-task stop | Evaluate keyword misses, false pauses per hour and delay through actual disarm |
| Streaming Zipformer ASR | Optional captioning | Measure sustained contention with inference and stop handling |
| faster-whisper | Offline comparator | Include chunking and endpoint delay |

Choose a model only after testing microphone routing, device changes and consent boundaries. Use visual captions first. Keep spoken output optional and test playback-induced activations. See [chapter 08](./08-bottleneck-solutions.md) for the allocator experiment and [chapter 11](./11-system-and-subsystem-design.md) for the listener lifecycle.
