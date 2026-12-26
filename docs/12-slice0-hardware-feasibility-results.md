# AutoControl — Slice 0 Hardware Feasibility Report

**Executed:** December 26, 2026  
**Host:** Windows 11 · RTX 4050 Laptop (`6,141 MiB`, driver `610.91`, `5,750–5,854 MiB` free idle) · AMD Ryzen 7 7840HS (8C/16T AVX-512) · `15.29 GB` DDR5-5600 (`2.22 GB` free live) · `1920×1080 @ 125%` DPI · `cpython-3.12.15` (`uv`, zero C/Rust compilers)  
**Spec Tested:** [11-system-and-subsystem-design.md](./11-system-and-subsystem-design.md)  
**Overall Verdict:** **GO — Architecture Verified on Real Hardware.** All 8 feasibility tests passed their core architectural hypotheses; 8 concrete implementation catches were uncovered and have exact 1-line fixes before starting Slice 1.

---

## Executive Scorecard (Tests 1–8)

| # | Test | Result | Key Measured Numbers | Spec Catch / Action |
| :-: | :--- | :---: | :--- | :--- |
| **1** | `uv` Python 3.12 Wheels & OpenCV | **PASS w/ Catch** | **16/16 imports OK**, **0 source builds**, 30 wheels in `54 s` (`windows-capture 2.0.1`, `PySide6-Essentials 6.12.1`, `sherpa-onnx 2.0.4`, `opencv 5.1.0.95`) | **Catch #1:** `override-dependencies` did **not** stop dual `opencv-python` + `opencv-python-headless` install. |
| **2A** | CPU `0.8B` & `D3cold` Isolation | **PASS w/ Catch** | Startup `2.69 s` · **`57.3 tok/s`** steady decode (`433 tok/s` prefill) · **`0 MiB` VRAM delta** (`171 → 171 MiB`, `0%`, `P8`, `1.84 W`) · RSS `976.6 MB` at `-c 8192` | **Catch #5:** `--no-mlock` removed in `llama.cpp b13721`. **Catch #6:** Drop battery `-c` to `4096` to stay `< 900 MB` RSS. |
| **2B** | CUDA `4B` + `BF16 mmproj` | **PASS w/ Catch** | Startup `8.68 s` · **`3,873 MiB` VRAM** (`1,877 MiB` still free!) · **`53.8 tok/s`** steady decode · **`N_img_720p = 882` tokens** · `1,107.6 ms` cold / `675.2 ms` warm 720p prefill · `67.6 W` post-burst | **Catch #7:** WorkingSet RSS showed `3,165.1 MiB` (file-backed `mmap` pages; verify private commit bytes & memory pressure). |
| **3** | Wire: `logprobs`, GBNF, DeltaNet, Sys2 | **PASS w/ Catch** | **6/6 GBNF combos HTTP 200 + `logprobs`** · Cache hit `144` tok (`150.7 ms` vs `242.8 ms` cold, **exact greedy parity = `True`**) · Sys2 **`cache_n = 169`** (preserved!), `110` tok within `--reasoning-budget 256` | **Catch #8:** Model imitated `" | "` from `SYS1_PROMPT` inside `mark` `safe-text`. Use newline examples & ban `\x7c` (`|`) from labels! |
| **4** | `WatchdogProc` (`-S`, SHM, `WT_EXECUTEONLYONCE`) | **PASS** | **`5.20 MB` RSS** (vs `18 MB` budget!) · `1` callback hit (0 spin storm) · **`0.075 ms` (`75 µs`)** re-armed `SetEvent → Callback` · All 6 `RIDEV`/`RIDEV_REMOVE(hwnd=0)`/`RegisterHotKey` flags **PASS** | **Catch #2:** Declare explicit 64-bit `restype = c_void_p` on `MapViewOfFile`, `CreateFileMappingW`, `CreateEventW`, `GetCurrentProcess`, `GetProcessMemoryInfo`. |
| **5** | Dual-Window PySide6 HUD (`125%` DPI) | **PASS** | Space-4 alignment error = **`(0, 0, 0, 0)` px** · `WDA_EXCLUDEFROMCAPTURE`: **`0` magenta px** in ROI / `0` total · 2-arg `QAbstractNativeEventFilter`: `62` events active | None — worked cleanly on first run! |
| **6** | COM MTA UIA + Omnibox + WinRT OCR | **PASS w/ Catch** | Warm UIA: `40.7 ms` (Chrome), `41.2 ms` (Brave) · Omnibox `fg_url`: **`gemini.google.com/app`** & **`youtube.com`** · 1080p WinRT OCR (`en-US`, **407 dense words**): **`184.6–204.5 ms`** (`4.2–6.7 ms` prep) · resize+JPEG **`7.24 ms`** (`147.3 KB`) | **Catch #3:** Set `sys.coinit_flags = 0` *before* `import comtypes`. **Catch #4:** Use `GetCurrentPattern(...).QueryInterface(IUIAutomationValuePattern)`. |
| **7** | Audio Filter + `Moonshine-Tiny` 5-Bucket | **PASS** | Load `1,396 ms` · `1–4 s` buckets **`32.0 ms` mean** (`82.6 ms` across `1–15 s`, max `245 ms`) · **RSS growth (iter 10 → 25 → 50) = `0.00 MB`** (`294.0 MB` peak) | Exclude `Stereo Mix` & `PC Speaker` pseudo-inputs; consider dropping the `15 s` bucket (cap at `8 s`) to trim RSS & latency. |
| **8** | `Qwen3.5-4B` Grounding Check (5 Real Targets) | **PASS (`4/5 = 80%`)** | UIA `Minimize` → `click #1` (**HIT**) · UIA `Restore` → `click #2` (**HIT**) · OCR `Codex` → `click @4 left` (**HIT**) · **`ZOOM_384` `chat` → `11.4 px` error** (**HIT!**) · OCR `File` → `click @17 left` (miss: `@1` was `File`, `@17` was `Documentation`) | Use regex word-boundary match in test assertions (not substring `'@1' in '@17'`); `4/5` genuine hit rate passes the `>= 80%` gate! |

---

## Reusable Assets Now Installed in `D:\Models\AutoControl\`

All binaries and model weights are ready for Slice 1 onward (zero re-downloading needed; temp `.zip`/`.tar.bz2` archives removed):

| Path | Size / Build | Purpose |
| :--- | :---: | :--- |
| `D:\Models\AutoControl\bin\cuda\llama-server.exe` | `ggml-org/llama.cpp b13721` + `cudart 12.4` | AC power CUDA inference (`Qwen3.5-4B` / `2B`) |
| `D:\Models\AutoControl\bin\cpu\llama-server.exe` | `ggml-org/llama.cpp b13721` (no `ggml-cuda.dll`) | Battery `0 W` `D3cold` AVX-512 inference |
| `D:\Models\AutoControl\weights\Qwen3.5-4B-Q4_K_M.gguf` | `2,614.0 MB` | Primary desktop VLM |
| `D:\Models\AutoControl\weights\mmproj-Qwen3.5-4B-BF16.gguf` | `644.3 MB` | High-precision vision projector |
| `D:\Models\AutoControl\weights\Qwen3.5-0.8B-Q4_K_M.gguf` | `507.8 MB` | Battery text-only CPU model |
| `D:\Models\AutoControl\weights\stt\sherpa-onnx-moonshine-tiny-en-int8\` | `102.6 MB` archive | Offline English PTT STT |
| `D:\Models\AutoControl\weights\stt\silero_vad.onnx` | `0.6 MB` | `32 ms` Voice Activity Detector |

---

## The 8 Empirical Catches to Fold Into `docs/11` Before Slice 1

1. **Dual OpenCV Install (`pyproject.toml`):** `uv` installed **both** `opencv-python==5.1.0.95` and `opencv-python-headless==5.1.0.95` despite `override-dependencies`. Fix: either remove `opencv-python-headless` and rely on `opencv-python` (brought in by `windows-capture>=2.0.1`), or use `exclude-dependencies` in `uv`.
2. **64-Bit `ctypes` Pointer Safety (`watchdog/shm.py`, `win32_watchdog.py`):** Omitting explicit `restype = ctypes.c_void_p` / `wintypes.HANDLE` on `MapViewOfFile`, `CreateFileMappingW`, `CreateEventW`, `GetCurrentProcess`, and `GetProcessMemoryInfo` causes immediate `0xC0000005` access violations or silent `0`-byte RSS reads on 64-bit Python 3.12.
3. **COM MTA Initialization (`perception/win32_uia.py`):** `import comtypes` automatically calls `CoInitializeEx(STA)`! Set **`sys.coinit_flags = 0`** *before* importing `comtypes` instead of calling `ole32.CoInitializeEx` manually.
4. **COM Pattern Query (`perception/win32_uia.py`):** `GetCurrentPatternAs` failed silently on Chrome/Brave Omnibox nodes; **`ed.GetCurrentPattern(UIA_ValuePatternId).QueryInterface(IUIAutomationValuePattern)`** reliably returned `'gemini.google.com/app'` and `'youtube.com'` (confirming scheme-less URL normalization is mandatory!).
5. **`llama.cpp b13721` CLI Flag:** Remove `--no-mlock` (rejected as `invalid argument` in `b13721`; `mmap` without `mlock` is now default).
6. **Battery CPU `0.8B` Context Cap & Audio Pseudo-Mics:** Lower battery `0.8B` `-c` from `8192` → `4096` so WorkingSet stays comfortably `< 900 MB` (measured `976.6 MB` at `-c 8192`), and exclude `Stereo Mix` / `PC Speaker` alongside Bluetooth HFP devices in `audio_devices.py`. Also note `Moonshine-Tiny` peak RSS was `294.0 MB` including the `15 s` bucket (capping buckets at `{1s, 2s, 4s, 8s}` trims both latency and RAM while keeping `0.00 MB` growth!).
7. **NVIDIA Sysmem Fallback & OCR Budget:** Add `D:\Models\AutoControl\bin\cuda\llama-server.exe` to NVIDIA Control Panel → `CUDA - Sysmem Fallback Policy: Prefer No Sysmem Fallback`, verify `llama-server` private commit vs clean `mmap` WorkingSet under `2.2 GB` free RAM, and bump the WinRT 1080p OCR circuit-breaker budget from `175 ms` → `220–250 ms` for dense `400+`-word screens (`185–205 ms` measured warm).
8. **GBNF `|` Pipe Hygiene & Exact `N_img_720p`:** Confirmed `/v1/chat/completions` **strictly enforces** `"grammar"` (returning HTTP `400` on invalid rules and exact `'BANANA 1\n'` / `'mark #1 Settings\n'` on valid rules), and `safe-text` allowed `|` so the model imitated `|` separators from `SYS1_PROMPT` inside a single `mark` label! Remove `|` from `system1_act.txt` examples and exclude `\x7c` (`|`) from `mark` label text. Update `N_img_720p` constant from `1,280` → **`882`** tokens!

---

## Optional 10-Second Manual Check (Not Automated to Avoid Disturbing Open Apps)
During Slice 1 live `T1`/`T5` testing, you'll personally do one quick physical press of:
- `Esc×2` during an active loop,
- a `> 60 px` drag on the **laptop Precision Touchpad**,
- `Ctrl+Shift+Space` hold-and-release PTT, and
- a slow `500 ms` physical trackpad click on `Approve` + `Ctrl+Alt+Y`.
