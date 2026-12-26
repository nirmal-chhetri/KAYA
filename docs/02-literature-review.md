# 02 — Literature Review & Open-Source Ecosystem Analysis

This survey synthesizes **17 recent 2026 arXiv papers** (retrieved via the `literature-search-arxiv` skill) alongside the leading open-source local Skydive implementations (`MiniSkydive`, `localdive`, `open-skydive`, `DroidRun`, `AutoGLM`). Every architectural decision in AutoControl traces back to empirical findings documented here.

---

## 1. Full-Duplex Real-Time Desktop Agents

### 1.1 `MiniSkydive` (Nanjing Univ. MiG Team, Dec 21, 2026)
* **Paper:** [arXiv:2612.35593v1](https://arxiv.org/abs/2612.35593v1) · **Code:** `MiG-NJU/MiniSkydive` (Apache-2.0)
* **Core Problem:** Existing open-source CUAs are turn-based with multi-second pre-action CoT; native full-duplex omni models (`Qwen3-Omni-30B`: 5.0% OSWorld, `MiniCPM-o 4.5`: 0.3% OSWorld) fail badly at GUI grounding; split frontend/backend duplex architectures suffer context fragmentation and visual drift.
* **Three Training-Free Breakthroughs (Directly Adoptable in AutoControl):**
  1. **Decoupled Perception & Line-by-Line Streaming Execution:** Background VAD + streaming ASR (`SenseVoice-Small` int8, ~20 ms partial latency) and frame-diff visual watcher trigger `wake(t)` immediately. The model streams **plain-text command lines** executed immediately on each newline; incoming speech barge-in instantly cancels the pending queue.
  2. **Act-First System 1 + Post-Action System 2 on ONE Model:** Toggles reasoning off (`thinking=disabled`) for an immediate short action burst (System 1), then runs low-effort post-action verification/planning (System 2) over the **post-action screen** $I_t^+$ using the exact same weights and shared context $H_t$. Transient thinking tokens $z_t$ are discarded after logging the verified plan.
  3. **Zero-Latency Rule-Based Rolling Compaction + External Disk Ledger ($M_t$):** Pins system prompt & active goal, drops idle monitoring ticks, strips raw image payloads from older turns deterministically (zero extra LLM call), and archives all raw timestamped screenshots/transcripts/logs on disk for on-demand `recall_history([t_a, t_b])`.
* **Key Results:** **47.5%** on OSWorld-Verified (matching deliberative CUAs with **18.4% fewer steps**), **453.0** on Skydive-Arena (#1 open-source, +226.2 pts over `Open-Skydive`), ~320–865 ms response latency, up to 5 actions/sec.

### 1.2 `Skydive-Neo` (Dec 22, 2026)
* **Paper:** [arXiv:2612.36607v1](https://arxiv.org/abs/2612.36607v1) · **Code:** `Skywalker-yqz/Skydive-Neo`
* **Key Insight:** Explains *why* end-to-end audio fine-tuning degrades GUI grounding and why ASR cascades lose vocal stress/pause cues. Attaches a causal audio adapter + slot-selective CrossLink ports (0.43% VLM ports) onto a frozen 27B VLM + post-hoc Multi-Token Prediction (MTP) head, reaching **47.50%** on voice OSWorld-Verified (vs. ~51.76% closed-source Skydive) at 470 ms (TP=2).
* **Takeaway for AutoControl:** A 27B model exceeds our 6 GB GPU and phone budgets, so **MiniSkydive's training-free streaming-ASR + single-VLM architecture** is the right fit for local hardware today, while keeping the audio adapter interface clean for future small native-duplex models.

### 1.3 Full-Duplex Benchmarks (`DuplexCUA-Bench` & `DuplexGUI`)
* **Papers:** [arXiv:2612.32416v2](https://arxiv.org/abs/2612.32416v2) · [arXiv:2612.26760v2](https://arxiv.org/abs/2612.26760v2)
* **Critical UX Failure Modes Exposed:**
  * **Side-talk false triggers:** When users spoke to someone else nearby, naive voice agents aborted or corrupted ongoing tasks (only 5% completion on GPT-Realtime 2.1 vs. 52.6% on Gemini 4 Live). **Design implication:** Support wake-word / push-to-talk / selective stop-word filtering ("AutoControl stop") instead of blindly interrupting on ambient room speech!
  * **Understanding ≠ Execution:** In `DuplexGUI`, even when collaborative frontends *understood* a mid-task user revision, only **18.2%–34.5%** actually executed the updated goal correctly because the executor context diverged. This reinforces MiniSkydive's **single shared context $H_t$** design.

---

## 2. On-Device Mobile & Low-Latency GUI Agent Architecture

### 2.1 `BlinkAgent` (Korea Univ. et al., Dec 16, 2026) — *Must-Know Mobile Bottleneck Data*
* **Paper:** [arXiv:2612.26032v1](https://arxiv.org/abs/2612.26032v1)
* **Empirical Measurements on Samsung Galaxy S26 Ultra (NPU, 8-bit weights):**
  * Existing 2B–3B GUI VLMs (`UI-TARS-2B`, `ScaleCUA-3B`, `InfiGUI-R1-3B`) take **26.1–32.5 s** for 2-step tasks and up to **95.2 s** for complex tasks (**≥79.6%** is VLM inference).
  * **Bottleneck 1 — Prefill Visual Tokens:** 1080×2400 screenshots = **5,646 visual tokens** (88.5% of input; past screenshots = 40.6%). Downscaling to **540×1200** drops visual tokens to **1,375** with **zero accuracy loss** (62.56% vs. 62.50%), while 405×900 / 270×600 degrade accuracy sharply.
  * **Bottleneck 2 — Autoregressive Decoding Dominates Mobile (~57–60% of step time!):** Compared to CPU, mobile GPU/NPU speeds up **prefill by 8.88× / 39.02×**, but speeds up **decoding by only 1.51× / 1.14×** (memory-bandwidth bound, ~97.8 ms/token!). Reasoning ON (~98 tokens = 9.5 s) vs. Reasoning OFF (~35 tokens = 3.48 s).
* **BlinkAgent's Solution:** UI-aware patch token reduction using the **accessibility tree** + direct single-prefill action/location heads + compact 30-token learned history + `ACTION_SET_TEXT` for typing → **2.05 s/step** (2.2× faster than fastest baseline, +10.7% task success).
* **Takeaway for AutoControl:** On local/mobile hardware, **never send >540×1200 phone frames**, **never keep raw past screenshots in prefill**, and **minimize decoded output tokens ruthlessly** (ultra-short DSL or single-token element ID selection).

### 2.2 `FireAnt` (Qualcomm AI Research, Dec 3, 2026) & `MobiCLI` (Dec 22, 2026) & `OS-Native Agents` (Dec 18, 2026)
* **Papers:** [arXiv:2612.06285v2](https://arxiv.org/abs/2612.06285v2) · [arXiv:2612.37049v1](https://arxiv.org/abs/2612.37049v1) · [arXiv:2612.29976v1](https://arxiv.org/abs/2612.29976v1)
* **Core Insight:** Pure pixel-clicking re-derives structure the OS already knows, multiplying turns, tokens, and failure points.
  * **`FireAnt`** uses structured OS/app APIs (such as Android `AppFunctions` / Intents) via a **Portable Action Layer**, Pareto-dominating pure GUI baselines in success vs. efficiency on-device.
  * **`MobiCLI`** (ICLR 2027) shows hybrid GUI+CLI dramatically boosts reliability on batch/file/system tasks.
  * **`OS-Native Agents`** achieves **78.4%** vs. **47.0%** for pure GUI agents with **51.1% fewer model calls** by routing OS events and native capabilities directly.
* **Takeaway for AutoControl:** Make AutoControl **Hybrid-First**: expose fast native OS tools (launch app, open URL, file ops, clipboard, Android Intents / `ACTION_SET_TEXT`, Windows UIA direct invoke) alongside pixel-level GUI control as the universal fallback.

### 2.3 `ExecDroid` (AAAI 2027, Dec 22, 2026) & `ColorGUI` (Dec 11, 2026)
* **Papers:** [arXiv:2612.36465v1](https://arxiv.org/abs/2612.36465v1) · [arXiv:2612.18323v1](https://arxiv.org/abs/2612.18323v1)
* **Core Insight:** Repeatedly running a VLM on recurring routines wastes compute.
  * **`ExecDroid`** compiles verified trajectories into parameterized, state-aware **Agentic Execution Programs (AEPs)**, cutting latency by **>83%** and tokens by **>99%** while maintaining **81.3% success with a 2B model** for retrieval/instantiation.
  * **`ColorGUI`** shows asynchronous memory compression cuts mean step latency by **28.4%–50.2%**, and failure-driven SOPs raise success by **+4.85%**.
* **Takeaway for AutoControl:** Include an optional **"Record / Compile Macro (AEP)"** store in Phase 1.5/2 so recurring personal workflows run deterministically in milliseconds without invoking the VLM on every click.

### 2.4 `IntentLoc` (ICLR 2027, Dec 19, 2026) & `Screenshots Are Not State` (Nov 29, 2026)
* **Papers:** [arXiv:2612.32063v1](https://arxiv.org/abs/2612.32063v1) · [arXiv:2611.39728v3](https://arxiv.org/abs/2611.39728v3)
* **Key Findings:**
  * Pure discrete coordinate-token prediction struggles on small targets (`IntentLoc` beats coordinate-token baselines by +10.6 pts via semantic spatial detection). In a training-free local setup, **Set-of-Mark (SoM) overlays built from the OS Accessibility tree** solve the exact same coordinate-precision problem!
  * **`Screenshots Are Not State`** proves agents silently create **duplicate side effects** (double payments, duplicate submits) when retrying an action whose state is still in-flight off-screen ("Regime III"). **Design rule:** implement **bounded settle-and-reconcile** waits and never auto-retry non-idempotent commits!

---

## 3. Security, Prompt Injection & On-Device Guardrails

### 3.1 `The Cost of Forgetting / LedgerGate` (Dec 19, 2026)
* **Paper:** [arXiv:2612.32538v1](https://arxiv.org/abs/2612.32538v1)
* **Critical Discovery:** Naive screenshot pruning (keeping only the last 3 frames) cut tokens by 24–40% but caused **"security-relevant context loss"**—dropping authorized completion rates sharply or losing track of user constraints. **LedgerGate** isolates security-relevant authorization facts in an external ledger immune to context compaction, blocking 100% of prohibited actions while preserving authorized completion.

### 3.2 `MobileGrail` (UC Davis, Nov 23, 2026) & `NebulaGuard` (Dec 17, 2026)
* **Papers:** [arXiv:2611.29847v1](https://arxiv.org/abs/2611.29847v1) · [arXiv:2612.27884v2](https://arxiv.org/abs/2612.27884v2)
* **Key Pattern (`MobileGrail`):** Maintains a compact **Recurrent Task State** $m_t = (c_t, d_t)$ separating:
  * `AUTHORIZED`: explicit user goal + parameters legitimately resolved earlier.
  * `UNAUTHORIZED`: untrusted instructions appearing in on-screen content (preventing tainting of `AUTHORIZED`).
  * `PROGRESS` ($d_t$): completed one-shot task operations (preventing replay/duplication).
  * Separates **`unsafe`** (committing step) from **`block`** (intervention window), cutting premature false blocks from 58.6% to 5.2% on a 4-bit **Qwen3.5-2B** running on Snapdragon 8 Elite.

### 3.3 `Vigil` (Dec 5, 2026) & `Conartist` (Nov 23, 2026)
* **Papers:** [arXiv:2612.08860v1](https://arxiv.org/abs/2612.08860v1) · [arXiv:2611.29977v1](https://arxiv.org/abs/2611.29977v1)
* **`Vigil`** proves deterministic symbolic pre-execution verification takes only **3.3 ms per action check** (zero neural overhead) while raising non-benign safety by +30 percentage points.
* **`Conartist`** demonstrates that **goal-pollution** prompt injections (embedding malicious steps that look logically consistent with the user's goal) bypass naive LLM consistency checks with up to **66.7% ASR**. Therefore, AutoControl **must not rely solely on prompting the VLM to "be safe"**—it needs deterministic OS-level policy gates + human confirmation on committing actions.

---

## 4. Comparison of Open-Source Local Skydive Implementations

| Project | Core Stack | Clever Idea Worth Borrowing | Limitation to Avoid |
| :--- | :--- | :--- | :--- |
| **`MiniSkydive`** (`MiG-NJU/MiniSkydive`) | `SenseVoice-Small` + Single VLM (System 1/2) + Rolling Context + Disk Ledger | Act-first System 1 + post-action System 2; line-by-line streaming DSL; zero-LLM rolling compaction | Built around cloud/large VLM (`DeepSeek-V4.1-Flash`); no Windows UIA/Android hybrid layer |
| **`localdive`** (`EschatiaLabs/localdive`) | `Moonshine` (`sherpa-onnx`) + Ollama (`4B` models) + `Deixis` pointer + Accessibility tree | **Single-forward-pass first-token probability scoring** over candidate Accessibility elements + `act_min_confidence` gate | Less fluid for multi-step open-ended planning when Accessibility tree is empty |
| **`open-skydive`** (`Valen-Team/open-skydive`) | `sherpa-onnx` Zipformer + Local OCR + Model-agnostic backend + MCP server | Smart Mode click approval; visual pointer overlays; exposing desktop actions as MCP tools | Stateless per-step loop (scores 14.4% OSWorld in MiniSkydive eval due to weak memory/planning) |
| **`DroidRun` / `AutoGLM`** | Android ADB / Accessibility + Manager-Executor feedback loop | Screen-hash stabilization check (~0.5 s) before re-evaluating; delegating text/form tasks to non-visual sub-agents | Primarily PC-tethered via ADB or heavy 9B cloud/workstation models |

---

## 5. Complete arXiv Citation List

All papers retrieved via the `literature-search-arxiv` skill (terms: https://info.arxiv.org/help/api/index.html):

1. `2612.37049v1` — *MobiCLI: Benchmarking CLI and Hybrid GUI-CLI Interaction for Mobile Agents* — https://arxiv.org/abs/2612.37049v1
2. `2612.36607v1` — *Skydive-Neo: An Open-Source Native Full-Duplex Voice Computer-Use Agent* — https://arxiv.org/abs/2612.36607v1
3. `2612.36465v1` — *ExecDroid: A State-Aware Compilation and Execution Framework for Efficient Mobile Automation* — https://arxiv.org/abs/2612.36465v1
4. `2612.35593v1` — *MiniSkydive: Exploring Open-Source Full-Duplex Agents for Real-Time Computer Use and Interaction* — https://arxiv.org/abs/2612.35593v1
5. `2612.32538v1` — *The Cost of Forgetting: Joint Execution and Context Optimization for Secure Computer-Using Agents* — https://arxiv.org/abs/2612.32538v1
6. `2612.32416v2` — *DuplexCUA-Bench: Benchmarking Full-Duplex Voice Agents for Computer Use* — https://arxiv.org/abs/2612.32416v2
7. `2612.32063v1` — *Reframing GUI Grounding as Intent-Level Object Detection* — https://arxiv.org/abs/2612.32063v1
8. `2612.29976v1` — *OS-Native Agents: Autonomous Task Management in the Dynamic Mobile World* — https://arxiv.org/abs/2612.29976v1
9. `2612.27884v2` — *NebulaGuard: A Unified Content-Safety and Action-Risk Guardrail for Mobile GUI Agents* — https://arxiv.org/abs/2612.27884v2
10. `2612.26760v2` — *DuplexGUI: Benchmarking Full-Duplex Interaction for GUI Agents* — https://arxiv.org/abs/2612.26760v2
11. `2612.26032v1` — *BlinkAgent: Rethinking On-Device VLM Inference for Low-Latency Mobile GUI Agents* — https://arxiv.org/abs/2612.26032v1
12. `2612.18323v1` — *ColorGUI Technical Report: A Robust Real-Device Mobile GUI Agent Built on Model-Harness Co-Evolution* — https://arxiv.org/abs/2612.18323v1
13. `2612.08860v1` — *Vigil: Automating Symbolic Verification for Mobile GUI Agents* — https://arxiv.org/abs/2612.08860v1
14. `2612.06285v2` — *FireAnt: Frugal Inference and Resource-Efficient Agent for On-device Phone Control* — https://arxiv.org/abs/2612.06285v2
15. `2611.39728v3` — *Screenshots Are Not State: Transactional Verification and Compilation for GUI Agents* — https://arxiv.org/abs/2611.39728v3
16. `2611.29977v1` — *Conartist: Adaptive Agentic Red-Teaming of Computer-Using Agents against Multi-Step Prompt Injection* — https://arxiv.org/abs/2611.29977v1
17. `2611.29847v1` — *MobileGrail: Learning Compact Guardrails for On-Device Deployable Mobile GUI Agent Safety* — https://arxiv.org/abs/2611.29847v1
