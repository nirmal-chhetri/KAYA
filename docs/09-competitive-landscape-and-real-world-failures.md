# 09 — Competitive Landscape, Real-World Failures & Verified Lessons

**Last updated:** December 25, 2026  
Before writing any code, we audited how commercial labs, academic groups, and open-source developers are building desktop and mobile GUI agents in 2025–2026—and verified the **actual bugs, GitHub issues, community complaints, and empirical failure rates** they hit in real deployments.

---

## 1. How Others Are Approaching Desktop & Mobile Control (2025–2026)

| System / Project | Architecture Approach | What Works Well | Verified Real-World Problems & Limitations |
| :--- | :--- | :--- | :--- |
| **OpenAI Skydive** *(Closed, Dec 2026)* | WebRTC live desktop video + raw audio tokens → cloud GPT-6.1 Terra + local macOS/Windows app & overlays | ~180–200 ms latency, full-duplex voice barge-in, visual overlays, 78.4% `DuplexCUA-Bench` | **Massive Pro quota burn** (users exhaust weekly limits in hours); cloud privacy barrier ("always watching"); 6/24 red-team prompt injections still reproduced. |
| **Microsoft `UFO2`** *(Desktop AgentOS)* | `HostAgent` + `AppAgents`, unified **UIA + WinCOM/API + OmniParser-v2** (IoU dedup), **Picture-in-Picture (PiP)** virtual desktop | Solves **"mousejacking"** via isolated PiP desktop; skips slow clicks via native COM/APIs | Heavy multi-agent token/latency overhead; speculative multi-action branching cascades into loops when unexpected popups appear; `OmniParser-v2` needs ~0.8 s *on an A100* (too heavy for 6 GB VRAM alongside a VLM). |
| **Simular `Agent S2` / `S3`** *(OSWorld ~70%+ SOTA)* | Generalist planner + **Mixture-of-Grounding** + native coding/CLI agent + Behavior Best-of-N rollouts | Near-human OSWorld accuracy by offloading file/data work to code instead of pixels | **Code–GUI Desynchronization:** GUI agent overwrites programmatic file changes because visual state wasn't refreshed; Best-of-N rollouts are impossible in real-time live OS use. |
| **ByteDance `UI-TARS-desktop`** *(Open-Source)* | Native end-to-end GUI VLM (`UI-TARS` 2B/7B/72B) inside an Electron desktop client | Clean single-model end-to-end GUI grounding without external YOLO/OCR | **Issue #591 ("Missing clicks"):** Windows **125%/150% DPI scaling** causes systematic coordinate offset → infinite click loops; **overlay self-click bug** (OS routes click to UI-TARS's own transparent floating window!); quantized local GGUF coordinate drift when `mmproj` is compressed; verbose pre-action CoT latency. |
| **`MiniSkydive`** *(NJU, Dec 2026)* | `SenseVoice-Small` local STT + off-the-shelf VLM (System 1 `think=OFF` / System 2 `think=ON`) + line-by-line DSL + disk archive | Proves training-free full-duplex works (~320–865 ms, 47.5% OSWorld, #1 open-source on `Skydive-Arena`) | Relies on pure screenshots (no Windows UIA / WinRT OCR / Android Accessibility hybrid), so small 2B–4B local models lose grounding precision without our hybrid layer. |
| **`localdive` / `open-skydive` / `freefall`** *(Community Clones)* | Local `sherpa-onnx` (`Moonshine` / `Zipformer`) + Ollama + downscaled screenshots / Accessibility | 100% local privacy; `localdive` scores candidate UI elements via first-token logprobs | Stateless/shallow memory (`Open-Skydive` 14.4%, `Freefall` 19.4% on OSWorld); unsigned binaries & rushed "vibe-coded" safety gaps; Windows path/backslash escaping & stdio hangs in MCP bridges. |
| **`browser-use` / Playwright / CDP** *(Web Specialists)* | Simplified DOM / Accessibility snapshot + direct Chrome DevTools Protocol (CDP) actions | Crushes pure pixel-clickers on multi-step web tasks (avoids the $0.99^{100} = 36\%$ compounding pixel-error wall) | Traps you inside a browser—cannot touch native Windows apps, File Explorer, Excel, Settings, or system dialogs. |
| **`DroidRun` / `Mobile-Agent` / `Open-AutoGLM` / `AppAgent`** *(Android)* | `AccessibilityService` XML dumps + VLM screenshots + ADB or on-device gestures | Manager-Executor with 0.5 s screen-hash stabilization (`DroidRun`); works across uncooperative mobile apps | **#1 Bug: Virtual Keyboard (IME) pop-up** shifts layout bounds & covers "Submit" buttons → infinite tap loops; **WebView & Flutter Skia** expose empty monolithic nodes; `AccessibilityService` gets `SIGKILL`ed by OEM battery managers on memory spikes. |
| **Android `AppFunctions` & `Gemini Nano` / Honor `YOYO`** *(OEM OS Layer)* | OS-level annotated schemas (`androidx.appfunctions`) + AICore small on-device LLM | Zero-UI structured execution when apps implement schemas cleanly | **Verified Hard Wall:** Invoking other apps' `AppFunctions` requires the system-privileged permission **`EXECUTE_APP_FUNCTIONS`**, restricted strictly to OEM/default system assistants! Third-party standalone APKs **cannot** call it on unrooted phones. |

---

## 2. Empirical Defect Taxonomy Across 40 Real GitHub GUI Agents (`MALVA` Study)

In **`Understanding Tool-Mediated Interaction Failures in Agentic GUI Software`** ([arXiv:2610.31698v1](https://arxiv.org/abs/2610.31698v1)), researchers audited **40 real open-source GUI agent repositories** (2,000 GitHub issues, 1,240 Windows 11 execution runs, **335 confirmed bugs**) and found **90% of apps suffer multiple tool-layer defects**—and **86.6% fail silently** without raising an error!

Here are all **11 confirmed real-world failure patterns** and the exact deterministic contract AutoControl uses to prevent each one:

| # | Real-World Defect (`MALVA` % of Apps Affected) | Real Bug Example in Other Projects | AutoControl's Deterministic Contract Fix |
| :-: | :--- | :--- | :--- |
| **1** | **Progress Check Failure (65%)** *(#1 most common bug!)* | `computer-use-ootb` opens a dropdown, taking a screenshot collapses it, and it reopens the dropdown forever; `Windows-Use` types into a dead field endlessly. | **Deterministic Loop Breaker:** Hash `(canonical_action, thumb_160x90_hash, uia_fingerprint)`. If 2 consecutive actions produce zero state delta, block repeat and force System 2 recovery or user escalation. Also capture via WGC (never steals focus or collapses open dropdowns!). |
| **2** | **Tool Schema Mismatch (63%)** *(#2 most common bug!)* | `screenAgent` crashes when LLM wraps output in ```` ``` ```` fences; `pywinassistant` crashes on `x=331 y=79` without commas; `Windows-Use` emits `functions.click`. | **Forgiving Canonical DSL Parser:** Strip code fences, `<think>...</think>` blocks, and minor punctuation variance automatically, while strictly validating final command verbs and numeric bounds. |
| **3** | **Lifecycle Propagation Failure (58%)** *(#3 most common bug!)* | **`desktop-agent` presses `Esc` to close a dialog, and its own `pynput` listener intercepts that synthetic `Esc` as a user stop signal and kills itself!** `Surf` keeps clicking a dead window handle. | **Injected-Event Provenance & `WatchdogShm` Windows:** Tag every AutoControl `SendInput` with magic `dwExtraInfo = 0x0A070C72`, guard intentional synthetic `Esc` via `WatchdogShm.esc_allow_until_qpc`, and enforce 3-factor UIA-immune hardware click proof (`WM_INPUT` `RI_MOUSE_LEFT_BUTTON_DOWN` + `GetMessageExtraInfo() != 0x0A070C72`) so AutoControl **never kills itself** and synthetic inputs **can never click our Approve button**! Propagate closed `HWND` / dead Accessibility handles as structured errors. |
| **4** | **Context Budget Overflow (48%)** | `OpenAgents` sends 8,542 UI tokens into an 8,192 limit; `autoMate` retains 20 full-res screenshots (255K tokens). | Hard client-side token counter (`total_tokens <= num_ctx - 512`), top-80 UIA pruning, 720p/540p frame cap, and zero-LLM epoch image stripping. |
| **5** | **Target Grounding Error (38%)** | `UI-TARS-desktop` misses clicks on 125%/150% Windows DPI (#591); `LaVague` clicks the center of a container whose center is covered by a child modal. | Per-Monitor-DPI-v2 + hit-test verification (`ElementFromPoint` / `WindowFromPoint` at target `(x, y)`): if center is occluded by an overlapping child/modal, sample an uncovered point or abort! |
| **6** | **Observation Hallucination (33%)** | `AppAgent` calls `tap(70)` when only 66 elements exist; `gemini-browser` outputs `done` on a file-save task without writing the file. | Reject out-of-range `#id` / `@id` indices with structured error feedback; require observable postcondition evidence (file exists / UI state changed) before accepting `done` on state-changing tasks. |
| **7** | **Missing Execution Preconditions (33%)** | `AppAgent` and `llama4-computer-use` type text before focusing the input box; `Surf` sends terminal input before the window opens. | `set #id <text>` automatically verifies/acquires focus (or uses direct `ValuePattern.SetValue` / `ACTION_SET_TEXT`), verifying readiness before typing. |
| **8** | **Parameter Semantics Error (25%)** | `actor-web-automation-agent` literally types the placeholder string `<CAPTCHA_TEXT>` into an input field; `autoMate` overrides a 200 px scroll with 500 px. | Reject unresolved `<PLACEHOLDER>` strings at the parser boundary; preserve exact normalized scroll deltas. |
| **9** | **Temporal Feedback Mismatch (20%)** | `cua` and `skyvern` return `completed=True` and grab the next screenshot *before* the OS finishes rendering; `Clevrr-Computer` drops spaces during ultra-fast typing. | Wait for pixel-diff / UIA stabilization window (`300–600 ms` bounded settle) before capturing post-action state; pace `KEYEVENTF_UNICODE` bursts cleanly. |
| **10** | **State Exposure Gap (18%)** | **`UI-TARS-desktop`'s own transparent status overlay intercepts its click meant for WhatsApp's Send button!** `SeeAct` misses off-screen horizontal scroll columns. | 100% click-through `WS_EX_TRANSPARENT` annotation layer + **auto-dodge HUD pill** (if target `(x, y)` overlaps the interactive Stop/Status pill rect, jump the pill to the opposite corner *before* `SendInput`!). Expose scrollbar state (`is_scrollable`) in UIA/Accessibility nodes. |
| **11** | **Escalation Boundary Failure (5%)** | `WebVoyager` and `LaVague` click CAPTCHA / human-verification pages 50 times until timeout. | Detect CAPTCHAs, 2FA/OTP prompts, login walls, `FLAG_SECURE`, and elevated UAC boundaries immediately and **pause for manual human completion** (never attempt to solve or bypass!). |

---

## 3. Additional Critical Findings From Late-2026 Empirical Studies

### A. Visual Authority Drift (`arXiv:2611.38080v1`, Nov 2026)
* **Finding:** Even with **zero malicious attacker**, commercial UI dark patterns ("Accept All Cookies", pre-highlighted blue `"Allow Full Access"` vs. subtle `"Only This Time"`, `"Upgrade & Continue"`) caused GUI agents' least-privilege compliance to collapse to **12%–40%** while task completion looked like 98%–100%!
* **AutoControl Fix:** Include consent/permission/subscription/cookie choice keywords (`Accept All`, `Allow All`, `Start Trial`, `Upgrade`, `Subscribe`) in our Layer 4 Policy Shield / least-privilege rule so the agent never silently grants broad third-party permissions or accepts paid trials.

### B. Android Virtual Keyboard (IME) Occlusion & Coordinate Shift (`DroidRun` / `Mobile-Agent` #1 Field Bug)
* **Finding:** Tapping an Android text field animates the soft keyboard up over ~250 ms, covering the bottom 40–45% of the screen and invalidating earlier node coordinates.
* **AutoControl Fix (Phase 2):**
  1. Always prefer `AccessibilityNodeInfo.ACTION_SET_TEXT` (sets text directly without opening the keyboard!).
  2. Query `AccessibilityService.windows` for `AccessibilityWindowInfo.TYPE_INPUT_METHOD` to get live `imeTopY`. If a target tap's `rect.bottom >= imeTopY`, automatically scroll the parent container (`ACTION_SCROLL_FORWARD`) or dismiss the IME (`performGlobalAction(GLOBAL_ACTION_BACK)`), wait `300 ms` for layout insets to settle, and re-fetch fresh `boundsInScreen` before dispatching the gesture!

### C. Non-Disruptive Execution ("Anti-Mousejacking" from `UFO2`) & Hybrid "Style Churn" (`Agent S3` / `OSWorld 2.0`)
* **Anti-Mousejacking:** Moving the user's physical cursor unnecessarily is jarring. Whenever a Windows UIA control supports `InvokePattern.Invoke()` or `ValuePattern.SetValue()`, trigger it programmatically (or use native `open`/file tools) **without hijacking the physical cursor**, falling back to `SendInput` mouse clicks only when UIA patterns aren't supported!
* **Eliminating "Style Churn" & Code–GUI Desync:** Give the planner a crisp routing hierarchy (1: Native OS/File tool → 2: UIA `#id` / OCR `@id` → 3: Pixel/ZoomClick) and **immediately invalidate cached UIA/frame observations** after any non-GUI tool executes so GUI and filesystem views never diverge.

### D. Pre-Execution Click Uncertainty Signal (`What Makes a Wrong Click?`, `arXiv:2612.06972v1`) & Bottleneck States (`GUITAR`, `arXiv:2609.34113v3`)
* `GUITAR` showed **60.4% of all GUI failures happen in just 20% of states** (modals, dropdowns, dynamic forms, permission gates).
* `What Makes a Wrong Click?` showed token/coordinate logprob entropy from standard decoding flags uncertain clicks *before* execution with zero extra model calls (`llama-server` returns token `logprobs` natively—allowing us to auto-trigger `ZoomClick` 1:1 refinement or user confirmation whenever coordinate token probability is low!).

---

## 4. Verification Summary: What Changed in AutoControl Because of This Audit

Checking how others fail in the wild directly prevented **6 subtle bugs** we would otherwise have shipped:
1. **Win32 `LLKHF_INJECTED` / `LLMHF_INJECTED` + `dwExtraInfo` provenance** so AutoControl's synthetic `Esc` or mouse moves never trip its own kill-switch—and can never click its own Approve button (`MALVA` #11).
2. **Auto-dodging HUD pill** + `WS_EX_TRANSPARENT` overlay so AutoControl never clicks its own floating UI (`UI-TARS-desktop` WhatsApp bug).
3. **Deterministic 2-step Loop Breaker** + WGC non-focus-stealing capture so open dropdowns never collapse into infinite reopen cycles (`computer-use-ootb` bug).
4. **Verified dropping Android `AppFunctions` as a universal third-party execution mechanism** (gated by privileged `EXECUTE_APP_FUNCTIONS`), relying instead on universal Android `Intent`s + `AccessibilityService` + `takeScreenshot()`.
5. **Android IME (`TYPE_INPUT_METHOD`) top-boundary check + `ACTION_SET_TEXT` first** to eliminate the #1 mobile keyboard occlusion loop (`DroidRun` / `AppAgent` bug).
6. **Code–GUI cache invalidation + Visual Authority Drift gates** (`Agent S3` + `VAD-Bench`).

---

## 5. Additional arXiv Papers Cited (via `literature-search-arxiv`)

*(Terms of use & per-paper license reminder: https://info.arxiv.org/help/api/index.html)*

* https://arxiv.org/abs/2610.31698v1 (*MALVA / MalvaGuard: Understanding Tool-Mediated Interaction Failures in Agentic GUI Software: An Empirical Study* — full PDF analyzed)
* https://arxiv.org/abs/2612.06972v1 (*What Makes a Wrong Click? An Empirical Analysis of Decision Reliability and Failure Detection in GUI Agents*)
* https://arxiv.org/abs/2611.38080v1 (*Visual Authority Drift: How GUI Choice Architecture Induces Authorization Failures in Agents*)
* https://arxiv.org/abs/2610.34384v1 (*AndroidFlux: Evaluating and Reward Modeling Failure Recovery Capabilities in Mobile Use Multimodal Agents*)
* https://arxiv.org/abs/2610.27645v2 (*Latent Failure, Distant Repair: Error Recovery of CUAs in Long-Horizon Cross-Application Workflows*)
* https://arxiv.org/abs/2609.34113v3 (*GUITAR: Structured Failure Diagnosis of GUI Agents via State Transitions*)
