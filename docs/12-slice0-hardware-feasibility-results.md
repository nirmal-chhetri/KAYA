# 12 — Slice 0 hardware feasibility results

**Reported test date** · December 26, 2026

**Host:** Windows 11 · RTX 4050 Laptop (`6,141 MiB`, driver `610.91`, `5,750–5,854 MiB` free idle) · AMD Ryzen 7 7840HS (8C/16T AVX-512) · `15.29 GB` DDR5-5600 (`2.22 GB` free live) · `1920×1080 @ 125%` DPI · `cpython-3.12.15` (`uv`, zero C/Rust compilers)

**Evidence source** · [Original scorecard and inventory at 6cea876](https://github.com/nirmal-chhetri/KAYA/blob/6cea87650324a95ef75f7db97b6116907a568b20/docs/12-slice0-hardware-feasibility-results.md) and [the design at that revision](https://github.com/nirmal-chhetri/KAYA/blob/6cea87650324a95ef75f7db97b6116907a568b20/docs/11-system-and-subsystem-design.md#L22-L31). The commit contains a summary without the benchmark scripts, raw traces or artifact hashes needed for independent reproduction.

**Decision · Continue bounded development.** Both inference paths ran. Slice 0 remains open. Implementing synthetic Slice 1 checks can proceed in parallel. Promotion still requires the [current exit evidence](./11-system-and-subsystem-design.md). Neither these historical samples nor the [offline tests](./13-engineering-and-verification.md) qualify a live adapter.

---

## Reported component outcomes

The session covered eight groups, with separate CPU and GPU probes in group 2. The outcome column describes what was demonstrated. Historical units and precision are preserved. A reported zero delta is limited by the sampling method.

| ID | Probe | Observed outcome | Reported measurements | Interpretation and follow-up |
| :-: | :--- | :---: | :--- | :--- |
| **1** | `uv` Python 3.12 Wheels & OpenCV | Imports succeeded | **16/16 imports OK**, **0 source builds**, 30 wheels in `54 s` (`windows-capture 2.0.1`, `PySide6-Essentials 6.12.1`, `sherpa-onnx 2.0.4`, `opencv 5.1.0.95`) | **1.** `override-dependencies` did **not** stop dual `opencv-python` + `opencv-python-headless` install. |
| **2A** | CPU `0.8B` | CPU inference ran | Startup `2.69 s` · **`57.3 tok/s`** steady decode (`433 tok/s` prefill) · **`0 MiB` VRAM delta** (`171 → 171 MiB`, `0%`, `P8`, `1.84 W`) · RSS `976.6 MB` at `-c 8192` | **5–6.** The build rejected `--no-mlock`. RSS exceeded the proposed 900 MB server threshold by 76.6 MB. Test 4,096 positions. |
| **2B** | CUDA `4B` + `BF16 mmproj` | Visual inference ran | Startup `8.68 s` · **`3,873 MiB` VRAM** (`1,877 MiB` reported free) · **`53.8 tok/s`** steady decode · **`N_img_720p = 882` tokens** · `1,107.6 ms` cold / `675.2 ms` warm 720p prefill · `67.6 W` post-burst | **7.** Server working set reached `3,165.1 MiB` (verify mapping residency, private commit and system pressure). |
| **3** | Wire: `logprobs`, GBNF, DeltaNet, Sys2 | Wire format accepted | **6/6 GBNF combos HTTP 200 + `logprobs`** · Cache hit `144` tok (`150.7 ms` vs `242.8 ms` cold, **exact greedy parity = `True`**) · Sys2 **`cache_n = 169`**, `110` tok within `--reasoning-budget 256` | **8.** The model copied a pipe separator into a mark label. Use newline examples and validate display labels. |
| **4** | `WatchdogProc` (`-S`, SHM, `WT_EXECUTEONLYONCE`) | Callback delivered | **`5.20 MB` RSS** (earlier estimate 18 MB) · `1` callback hit (0 spin storm) · **`0.075 ms` (`75 µs`)** rearmed `SetEvent → Callback` · All 6 `RIDEV`/`RIDEV_REMOVE(hwnd=0)`/`RegisterHotKey` flags **PASS** | **2.** Check exact ABI signatures. A BOOL result differs from a pointer. |
| **5** | Dual-Window PySide6 HUD (`125%` DPI) | Aligned in one setup | Space-4 alignment error = **`(0, 0, 0, 0)` px** · `WDA_EXCLUDEFROMCAPTURE`: **`0` magenta px** in ROI / `0` total · 2-arg `QAbstractNativeEventFilter`: `62` events active | Repeat across monitors, scaling changes and capture backends with a visible positive control. |
| **6** | COM MTA UIA + Omnibox + WinRT OCR | Both time targets exceeded | Warm UIA: `40.7 ms` (Chrome), `41.2 ms` (Brave) · Address display text: **`gemini.google.com/app`** & **`youtube.com`** · 1080p WinRT OCR (`en-US`, **407 dense words**): **`184.6–204.5 ms`** (`4.2–6.7 ms` prep) · resize+JPEG **`7.24 ms`** (`147.3 KB`) | **3–4, 7.** Verify per-thread COM setup and typed pattern queries. Both UIA samples exceed 40 ms. Dense OCR alone exceeds 175 ms. |
| **7** | Audio Filter + `Moonshine-Tiny` 5-Bucket | Short run stable at sampled points | Load `1,396 ms` · `1–4 s` buckets **`32.0 ms` mean** (`82.6 ms` across `1–15 s`, max `245 ms`) · **RSS growth (iter 10 → 25 → 50) = `0.00 MB`** (`294.0 MB` peak) | **6.** Measure peak with the host present. Test the selected microphone and shorter caps separately. |
| **8** | `Qwen3.5-4B` Grounding Check (5 Real Targets) | 4/5 correct (80%) | UIA `Minimize` → `click #1` (**HIT**) · UIA `Restore` → `click #2` (**HIT**) · OCR `Codex` → `click @4 left` (**HIT**) · **`ZOOM_384` `chat` → `11.4 px` error** (**HIT**) · OCR `File` → `click @17 left` (miss: `@1` was `File`, `@17` was `Documentation`) | Compare parsed target IDs exactly. One of five targets was wrong. This smoke result cannot certify safety or accuracy. |

## Comparison with the design targets

| Decision | Evidence and limitation | What would settle it |
|---|---|---|
| AC step time | The cold 720p prefill alone took 1,107.6 ms. The warm sample leaves 224.8 ms of a 900 ms step before counting other work. Neither sample estimates a percentile. | Time whole steps by route, including retries and verification. Evaluate P50 ≤900 ms and P95 ≤1,800 ms using a [preregistered workload mix](./10-methodology-intuitive-scientific-engineering.md). |
| Perception | UIA exceeded 40 ms by 0.7–1.2 ms. The 407-word OCR samples exceeded the entire 175 ms budget by 9.6–29.5 ms before other stages. | Trace UIA alone and conditional OCR on matched sparse and dense fixtures. Measure completion, timeouts and missed safety evidence separately. |
| Host memory | The watchdog and speech readings leave a hypothetical `450 − 5.20 − 294.0 = 150.8 MB` for everything else inside the host cap. The probes were separate and may include overlapping runtime costs. | Measure simultaneous summed working sets with HUD, OCR, capture and speech active. Include server demand separately in [system admission](./03-hardware-and-models.md). |
| GPU power and pressure | The 171 MiB reading did not change. The GPU reported P8 and 1.84 W. No [D3cold transition](https://learn.microsoft.com/en-us/windows-hardware/drivers/kernel/supporting-d3cold-in-a-driver) or zero fallback was established. | Compare matched idle and CPU-only periods, inspect power transitions without waking the GPU and track consumer-specific residency and fallback under load. |
| STOP | The 75 µs interval starts at a software event and ends at a callback. It omits physical input, cancellation and cleanup. | Run [T1](./05-safety-and-security.md) with physical devices under nominal and stressed loads. Include misses. |
| Grounding | The selected five examples mix UIA, OCR and a crop. The model confused `@1` and `@17`. No live click or resulting app state can be inferred from those predictions. | Keep these five as regression fixtures outside the independent [grounding evaluation](./10-methodology-intuitive-scientific-engineering.md). |

**Latency estimate.** If the Chrome UIA sample, resize with JPEG, warm image prefill and ten output tokens ran serially at the reported rate, they would consume `40.7 + 7.24 + 675.2 + 10 × 1,000 / 53.8 ≈ 909.0 ms`. This calculation omits capture, scheduling, policy, dispatch and verification. Overlap, different prompts and first-token accounting can change it. A measured step trace takes precedence.

**Cache evidence.** The single reported 242.8 → 150.7 ms comparison is a 37.9% reduction. It covers a different request from the 720p timings. One matching greedy output and one System 2 cache count cannot establish H2 across changed prompts and images.

## Reported test-host inventory

These paths and sizes were reported on the test host. Verify presence, exact bytes, hashes, license and matching model and projector before reuse. The inventory lists no 2B weights.

| Path | Size / Build | Purpose |
| :--- | :---: | :--- |
| `D:\Models\AutoControl\bin\cuda\llama-server.exe` | `ggml-org/llama.cpp b13721` + `cudart 12.4` | AC CUDA probe with Qwen3.5-4B and its projector. The 2B alternative remains untested. |
| `D:\Models\AutoControl\bin\cpu\llama-server.exe` | `ggml-org/llama.cpp b13721` (no `ggml-cuda.dll`) | CPU text probe. An unchanged VRAM sample does not demonstrate GPU power-off. |
| `D:\Models\AutoControl\weights\Qwen3.5-4B-Q4_K_M.gguf` | `2,614.0 MB` | Primary desktop VLM |
| `D:\Models\AutoControl\weights\mmproj-Qwen3.5-4B-BF16.gguf` | `644.3 MB` | High-precision vision projector |
| `D:\Models\AutoControl\weights\Qwen3.5-0.8B-Q4_K_M.gguf` | `507.8 MB` | Battery text-only CPU model |
| `D:\Models\AutoControl\weights\stt\sherpa-onnx-moonshine-tiny-en-int8\` | `102.6 MB` archive | Offline English PTT STT |
| `D:\Models\AutoControl\weights\stt\silero_vad.onnx` | `0.6 MB` | `32 ms` Voice Activity Detector |

---

## Eight follow-up decisions

1. **OpenCV.** The override allowed two distributions. Test one distribution in a clean locked environment as specified in [11, section 5.2](./11-system-and-subsystem-design.md). Include actual frame conversion.
2. **Windows ABI.** Declare complete argument and return types. [MapViewOfFile](https://learn.microsoft.com/en-us/windows/win32/api/memoryapi/nf-memoryapi-mapviewoffile) returns a pointer. CreateFileMappingW, CreateEventW and GetCurrentProcess return handles. [GetProcessMemoryInfo](https://learn.microsoft.com/en-us/windows/win32/api/psapi/nf-psapi-getprocessmemoryinfo) returns BOOL and writes the counters to the supplied structure. Recheck sizes, error paths and RSS before relying on the reading.
3. **COM.** The probe used `sys.coinit_flags = 0` before importing comtypes. Check the first import and apartment on the actual UIA thread. Follow [per-thread initialization and balancing rules](https://learn.microsoft.com/en-us/windows/win32/api/combaseapi/nf-combaseapi-coinitializeex).
4. **Pattern access.** The probe obtained scheme-less address text through `GetCurrentPattern(...).QueryInterface(IUIAutomationValuePattern)`. Verify live control identity and query failures. Never infer a trusted origin (`fg_verified_origin`) or automatically navigate from incomplete display text; route scheme-less strings to `fg_display_address` for restriction-only screening.
5. **Server CLI.** The reported b13721 build rejected `--no-mlock`. Save the specific binary's help output and omit unsupported arguments.
6. **Battery and speech.** The 8,192-position CPU sample exceeded 900 MB RSS. Trial 4,096 separately. Compare 8 s and 15 s speech caps, verify selected hardware and reject loopback sources. The short run cannot establish steady-state memory or savings.
7. **Pressure and latency.** Measure commit, residency and fallback without automatically changing driver settings. Retain the 175 ms perception target. Evaluate a 220–250 ms dense OCR deadline separately from the performance target. Missing required evidence blocks publication regardless of timeout.
8. **Model response.** A successful grammar probe does not validate semantics. Use newline examples and reject separator imitation in display labels. Preserve authorized literal payloads. The 882-token observation belongs to this image and build. Count actual chunks for each request.

---

## Remaining physical checks
Use disposable fixtures after independent cancellation and readiness checks. Run physical STOP and approval checks before enabling affected actions. Test PTT before enabling voice in Slice 4. Record misses, latency, ownership cleanup and residual work.

- Test the emergency chord and double Escape during an active loop.
- Test a drag over 60 physical pixels on the laptop Precision Touchpad and movements near the threshold. Include genuine input during expected motion.
- Hold and release `Ctrl+Shift+Space`, including release of each individual key.
- Test a slow 500 ms physical approval click and `Ctrl+Alt+Y` independently, then stale, simultaneous and repeated events. Require at most one valid consumption.
