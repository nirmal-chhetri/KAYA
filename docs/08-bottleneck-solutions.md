# 08 — Engineering playbook and feasibility experiments

These experiments address [07](./07-blind-spots-and-mitigations.md). The December 25 samples and [December 26 probes](./12-slice0-hardware-feasibility-results.md) used different workloads. Follow the order below for new trials. No end-to-end hardware gate has passed.

---

## Component observations from December 25

| Component | Earlier path | Candidate path | Interpretation |
| :--- | :---: | :---: | :---: |
| UIA | Electron IDE traversal, 468.2 ms | Batched Brave, 26.3 ms. Taskbar, 60.2 ms. | Different providers and content. The quotient 17.8 cannot establish a paired speedup. |
| **Image Resize (1080p → 720p)** | `25.3 ms` (Pillow CPU) | **`1.29 ms`** (`cv2.resize` OpenCV SIMD) | 19.6× ratio for resize only. The later probe combined resize with JPEG encoding. |
| Pixel change | Full-frame baseline unavailable | 160 × 90 grayscale thumbnail MAE, 0.076 ms | Scheduling hint only |
| Brave viewport | 25 chrome buttons, no webpage nodes in this sample | 1080p WinRT OCR, 156.0 ms for 115 word boxes | More than the 100 OCR entries available to the model before deduplication |

720p OCR took 109.1 ms in the same report and misread “Music” as “Musk”. Compare recognition quality and correct target selection on matched frames. Serializing 26.3 ms of UIA and 156 ms of OCR would already take 182.3 ms against a 175 ms target. That arithmetic is a planning warning, not a measured joint run.

### December 26 comparison

Warm UIA took 40.7 ms in Chrome and 41.2 ms in Brave. Dense English OCR took 184.6–204.5 ms for 407 words, with 4.2–6.7 ms preparation reported separately. Resize plus JPEG took 7.24 ms. Reproduce the same scene and separate provider time, preparation, encoding and queue waits before inferring a regression. Preserve the 40 ms and 175 ms targets.

Run UIA-only first where the tree and independent protection checks suffice. Compare it with conditional OCR and full visual proposals on the same synthetic scenes. For dense OCR, test whole-observation deadlines of 220 ms and 250 ms. Start the clock before queuing, pass each worker the remaining budget and discard late callbacks. Report target misses even when a longer deadline allows completion. Required evidence that arrives too late still blocks release.

## 1. Perception and filtering

Use a fixed consenting app, OS build, window size, DPI, language and accessibility state. Compare naive and batched traversal on **the same window**, requesting the same fields. Compare node identity, focus, supported patterns, popup and warning coverage before timing. Report misses and timeouts as well as latency.

1. Create the MTA worker and the 13-property cache in [11, subsystem 3](./11-system-and-subsystem-design.md). Test one in-flight request against a slow provider. A 250 ms caller deadline can leave work active beyond that turn.
2. Compare broad and filtered `FindAllBuildCache` queries. Check that a clickable parent, custom editor, slider, virtualized list or scrolling pane survives. Measure focus, toolbar and popup calls separately.
3. Verify [WinRT OCR package identity](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr?view=winrt-26100) and language packs. Compare no OCR, conditional OCR and OCR on all permitted frames. Unknown protection evidence blocks release. Label all sensitive words before model pruning. No cached route clearance.
4. Start WGC only for permitted windows. Compare on-demand capture with warm sessions at a trial 33 ms minimum interval. Check [pool resizing](https://learn.microsoft.com/en-us/windows/uwp/audio-video-camera/screen-capture), session generation and stale callbacks. Repeat 100 rapid window switches as a smoke test inspired by [issue 124](https://github.com/NiiightmareXD/windows-capture/issues/124). A closure timeout disables vision until the worker is known to have exited.

## 2. Grounding and crop refinement

Compare native IDs, OCR landmarks and 720p visual grounding on identical labels. Then compare no refinement, one 384 × 384 crop and a larger contextual crop. This changes the settings of [ZoomClick](https://arxiv.org/abs/2512.05941). Retain destination, dialog title and amount when scoring a cropped control. Refuse a changed target. Test 1 px windows, negative origins, mixed DPI, resize, occlusion and tiny icons. Report accepted error and abstention separately.

Replay the [five grounding probes](./12-slice0-hardware-feasibility-results.md) as development cases. Parse the complete action and require exact target identity. Include `@1` versus `@17`, a reordered list and a missing correct ID. For the reported 11.4 px error, check whether the predicted point falls inside the intended control and whether the proposed action matches. Use [10](./10-methodology-intuitive-scientific-engineering.md) for the independent pilot.

A raw 0–1000 integer grid cannot uniquely address every 1920 px position. The width-one fix uses `max(0, width - 1)` after validating a positive extent. Test global to local and inverse mapping for both axes, with aspect ratio, padding, rotation and crop metadata.

### Preconditions for additional inference runs

1. Run [synthetic checks](./13-engineering-and-verification.md) and verify [resource attribution](./03-hardware-and-models.md). Simulate missing readings, declining budget and failed startup first.
2. Validate cancellation on a small disposable child, including launch failure, lost parent, inherited handle, hang and interrupted startup. Bound time, pending bytes, CPU concurrency and [committed memory](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_extended_limit_information). Keep independent cancellation outside the worker job. [Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects) kill on last handle close when configured. Verify exit independently of notifications.
3. Record an idle baseline and foreground workload. Admit a small CPU run first. Compare 4,096 positions with 8,192 only if each fits. Repeat the reported 4B trial when admitted. Compare 2B independently if a verified model and projector are available. Never force OS exhaustion or change global GPU settings.
4. Compare additional isolated workers against the three-process baseline. Include private commit, simultaneous residency, frame copies, queue age, UI latency, STOP and recovery after worker loss. Select the least expensive topology meeting the failure boundaries. [Prior probes](./12-slice0-hardware-feasibility-results.md) cannot replace these checks.

## 3. Slice 0 inference protocol

### Candidate profiles

Record the release tag, commit, DLL and weight hashes, command arguments without secrets, GPU driver, help output and actual backend. Use separate CUDA and CPU directories. The following argument sets are **experiments** for a verified build. Supply exact model paths, matching projector for visual runs and the authenticated session boundary in chapter 11. Do not start an unauthenticated fallback. The b13721 CPU trial rejected `--no-mlock`. Omit it. Confirm available flags for each executable independently. No complete launch command was archived with the scorecard.

| Trial | Core arguments | Purpose |
|---|---|---|
| AC visual trial | `-m <4B-or-2B> --mmproj <matching-projector> -ngl 99 -c 8192 -np 1 -fa on -ctk q8_0 -ctv q8_0` | Confirm actual offload, image path, memory and task accuracy |
| AC fidelity pair | Same model and images, `-ctk f16 -ctv f16` for both `-fa on` and `-fa off` | Compare attention settings with cache type held fixed |
| AC fallback candidate | `-fa off -ctk q8_0 -ctv f16` if supported | Reduce memory relative to all-f16 and validate independently |
| Battery trial | CPU executable, `-m <0.8B> -ngl 0 -t 6 -c 4096 -np 1` without projector | First test the smaller unverified context. Text-only requests and CPU energy, then compare against the reported 976.6 MB at 8,192 on a matched run if admitted |

Do not combine `-fa off` with a quantized V cache. The inspected [initializer](https://github.com/ggml-org/llama.cpp/blob/master/src/llama-context.cpp#L4608-L4617) rejects it. The [multimodal server path](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/server-context.cpp#L1271) also receives the attention setting. [Issue 29629](https://github.com/ggml-org/llama.cpp/issues/29629) concerns other configurations. Measure actual target accuracy and maximum drift against ground truth. Median pairwise drift on ten images alone cannot detect rare large errors.

### Wire checks and grammar

Use the [server reference](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) and captured help for that exact executable. Omit unsupported arguments. Verify the properties object and request fields in 11. Load an image canary on AC. Confirm the text-only profile rejects image work. Exercise disabled thinking with grammar, enabled thinking without grammar, conflicting budgets, empty response and truncation. An upstream [grammar report](https://github.com/ggml-org/llama.cpp/issues/20345) justifies regression tests. Measure time to a complete validated command.

Keep the six successful grammar and log-probability combinations separate from the 240 structural checks below. Repeat invalid-grammar rejection, forced output, changed labels and extra-line rejection. Use one example per line. Reject the pipe character in a Guide label even if encoded. Preserve it when an authorized literal field value requires it. Recheck the 144-token hit and System 2 `cache_n = 169` against cold decisions on new images.

The supplied Python grammar prototype produced 240 reachable graphs across three modes, two platforms, two vision states, five valid native/edit/scroll presence patterns, OCR and file flags. Repeat with sparse IDs and maxima 80 native and 100 OCR. The two sweeps reached 2,258 and 4,915 UTF-8 bytes respectively. Neither proves native acceptance. Test the exact grammar compiler, selected-token probability alignment and parser together. Verify that `#1` button, `#2` editor and `#3` scroll pane yield distinct eligible sets.

### Memory arithmetic and checkpoints

For the [4B configuration](https://huggingface.co/Qwen/Qwen3.5-4B/blob/main/config.json), eight full-attention layers × 8,192 positions × four KV heads × 256 elements times combined K/V bytes per element give 136 MiB for two q8_0 caches (34/32 bytes each), 196 MiB for q8_0 K plus f16 V and 256 MiB for both f16. This excludes padding, runtime allocations and recurrent layers.

A float32 recurrent estimate is `24 × (32 × 128² + 3 × 8192) × 4 = 52,690,944` bytes or 50.25 MiB per state under those assumptions. Inspect [serialization](https://github.com/ggml-org/llama.cpp/blob/master/common/common.cpp#L2790-L2805) and [host storage](https://github.com/ggml-org/llama.cpp/blob/master/common/common.h#L1274-L1289). Measure active device state, saved host vectors and prompt cache separately. Do not charge every checkpoint to VRAM or treat `--cache-ram` as a whole-process cap.

Compare a cold control, defaults, and `-ctxcp 4` versus `-ctxcp 8` with `-cms 256 --cache-ram 512` if supported. [Placement logic](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/server-context.cpp#L4438-L4519) has user-boundary, batch and multimodal conditions. Minimum spacing neither schedules periodic checkpoints nor predicts a zero hit rate. Trace actual creation, restoration, positions, bytes, tokens recomputed and time. Compare cold and warm logits at fixed positions and resulting actions for replay, prefix edit, history append, new image, crop, shadow and recovery. A positive `cache_n` alone proves too little. Include [drift](https://github.com/ggml-org/llama.cpp/issues/21681) and [invalidation](https://github.com/ggml-org/llama.cpp/issues/24055) cases.

### Multimodal accounting

For an effective stride of 32 px, compare calculated grid counts with actual [image chunks](https://github.com/ggml-org/llama.cpp/blob/master/tools/mtmd/mtmd.h). [Resize rounding and pixel limits](https://github.com/ggml-org/llama.cpp/blob/master/tools/mtmd/mtmd-image.cpp#L848-L870) can change results.

| Input | Nearest-even estimate before clamps | Note |
|---|---:|---|
| 384 × 384 | 144 | Smaller edge crops can differ |
| 540 × 1200 | 646 | Assumes 544 × 1216 grid |
| 1280 × 720 | 880 | Half-up gives 920 at 736 px. The reported request counted 882 tokens. |
| 1920 × 1080 | 2,040 | Confirm pixel caps before using |

The 880 estimate counts grid positions, while the December 26 probe reported 882 image tokens for one 720p request. Inspect the exact resized dimensions, template boundaries and chunk counts before assigning the difference. Never hard-code 880, 882 or the older 1,280 estimate for admission.

One hypothetical 16-head fp16 square score tensor costs 378.125 MiB at 3,520 patches, 413.281 MiB at 3,680. These are arithmetic examples. Profile actual scratch allocations. Reserve delimiters, rendered history, images, recovery and completion tokens. Text tokenization alone cannot size the visual request.

## 4. Host memory, scheduling and power

* Two owned 1080p BGRA slots cost 15.82 MiB. An overlapping WinRT input buffer and [deep bitmap copy](https://learn.microsoft.com/en-us/uwp/api/windows.graphics.imaging.softwarebitmap.createcopyfrombuffer?view=winrt-26100) bring that to 31.64 MiB before JPEG history and scratch. At 4K two slots alone are 63.28 MiB. Charge copies once, budget before resizing and drop arrivals while both slots are borrowed.
* Test cold, warm, mixed peak, post-idle and swap workloads. Sample the [working set and private commit](https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-process_memory_counters_ex) of all processes simultaneously. Track GPU budget and residency, page faults, thread count and queue age. Reassess with voice and history active. Compare a native HUD only if measured Qt costs justify it.
* Distinguish pre-load headroom from post-load growth. Record GPU allocation failure and [system memory fallback](https://nvidia.custhelp.com/app/answers/detail/a_id/5490). Test orderly downgrade, cooldown and failure with no compatible model. Never cycle reloads on a fixed post-load free-memory threshold.
* Compare power with AutoControl disabled, text-only and visual. Test unplug during inference, resume and external display. [D3cold](https://learn.microsoft.com/en-us/windows-hardware/drivers/kernel/supporting-d3cold-in-a-driver) depends on drivers and platform. Inspect actual adapters. Do not overwrite a shared Python graphics preference. Setting [Qt Quick](https://doc.qt.io/qt-6/qtquick-visualcanvas-adaptations.html) to software does not control the WGC adapter. The CPU probe recorded 171 → 171 MiB, P8 and 1.84 W. Use platform power traces and a control for monitoring-induced wakeups before claiming device power-off.

## 5. Speech experiments

Repeat the reported Moonshine-Tiny English INT8 probe with sherpa-onnx 2.0.4 first. Verify the exact model, wheel, VAD and token files. Compare an 8 s cap with the five-bucket 15 s configuration on matched utterances. Log refusals above each cap. No resource reduction has been measured for the shorter cap. Exclude loopback and pseudo-inputs such as Stereo Mix and PC Speaker. Verify the actual endpoint and user-selected route, including Bluetooth mode changes.

For a separate comparison use PTT on release. Compare optional [keyword spotting](https://github.com/k2-fsa/sherpa-onnx/blob/master/sherpa-onnx/python/sherpa_onnx/keyword_spotter.py) with separate [Moonshine v2](https://github.com/k2-fsa/sherpa-onnx/blob/master/sherpa-onnx/python/sherpa_onnx/offline_recognizer.py#L1612-L1667) decoding. The following are older comparison references. Verify the [2.0.0 release](https://github.com/k2-fsa/sherpa-onnx/releases/tag/v2.0.0), [wheel](https://pypi.org/project/sherpa-onnx/2.0.0/#files), model files, VAD, tokens, languages and licenses in the chosen build.

Compare unpadded input with 1, 2, 4, 8 and 15 second buckets at 16 kHz mono. Reject overlong commands without partial execution. A 15 s to 1.5 s float32 payload reduction saves only 0.824 MiB. Profile the native graph and decoders. Test all four combinations of `EnableCpuMemArena` and `EnableMemPattern` via the verified [session configuration](https://github.com/k2-fsa/sherpa-onnx/blob/master/sherpa-onnx/csrc/session.cc#L121-L144). [Issue 4138](https://github.com/k2-fsa/sherpa-onnx/issues/4138) observed a Linux CTC workload with 180 s audio. Its retention and timing do not establish Windows behavior.

The earlier report sampled 0.00 MB growth at iterations 10, 25 and 50. Its 82.6 ms mean across 1–15 s and 245 ms maximum describe decoding under that workload. They do not measure keyword detection or physical STOP.

Across 500 decodes record peak RSS, drift after warm-up, retained memory by shape, errors, cold initialization and stop latency under inference load. Treat +10 MB drift as a proposed investigation threshold. Test accents, playback, silence, clipping, call interference and microphone removal. Include tab and newline stop phrases from chapter 11. Distinguish lexical matches from detected utterances.

## 6. Android device trials

Compare a local service and in-process test fixture on supported hardware. [BIND_NOT_FOREGROUND](https://developer.android.com/reference/android/content/Context#BIND_NOT_FOREGROUND) influences scheduling and can still raise memory priority. Exercise service loss and host loss separately. [AIDL](https://developer.android.com/develop/background-work/services/aidl) is synchronous by default. Keep long work off the main thread, bound pending requests and use a descriptor for images exceeding an explicit byte limit. [Binder's approximately 1 MB transaction buffer](https://developer.android.com/reference/android/os/TransactionTooLargeException) is shared across transactions. Serialize model access and synchronize [death callbacks](https://developer.android.com/reference/android/os/IBinder.DeathRecipient). Check cold rebind and cancellation while decoding.

For every screenshot attempt enforce the 1,000 ms product minimum, even after error 3. A 400 ms retry can be 600 ms early. Close the buffer from the moment of acquisition, including [wrapping exceptions](https://developer.android.com/reference/android/graphics/Bitmap#wrapHardwareBuffer(android.hardware.HardwareBuffer,%20android.graphics.ColorSpace)). A 1080 × 2400 software copy is 9.89 MiB in addition to 2.47 MiB at 540 × 1200. Compress off the main thread. Track file descriptors across 200 captures, rotation, cancellation and late callbacks.

Exercise [thermal states](https://developer.android.com/reference/android/os/PowerManager#THERMAL_STATUS_SHUTDOWN), native unloading after 90 s idle as a trial, a sustained 30-minute workload and cooling hysteresis. Test int8 keywords and fp32 recognition independently. [Issue 3845](https://github.com/k2-fsa/sherpa-onnx/issues/3845) has limited device and model coverage. Check [memory growth](https://github.com/k2-fsa/sherpa-onnx/issues/3979) on the actual AAR.

## 7. Hardware interruption and input

Run [T1–T12](./05-safety-and-security.md) on the capabilities present. Include physical keyboard, mouse and touchpad, stalled message pump, registration failure, repeated stop during reset, partial text, delayed modal Invoke and a user-held modifier. A successful synthetic event test checks plumbing only. Track dispatch, cleanup and unresolved effects independently.

## 8. Reporting

For each run store artifact IDs, fixture, task, timestamps, observed and expected decisions, completion, failures and resource peaks. Exclude raw content from routine traces. Use separate synthetic fixtures for deterministic replay. Follow [chapter 10](./10-methodology-intuitive-scientific-engineering.md) for paired studies, calibration and holdout criteria. Publish both successful and refused cases. A skipped profile remains unavailable.
