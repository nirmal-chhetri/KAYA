# 10 — Capstone Methodology: Approaching AutoControl Intuitively, Scientifically, Through Systems Engineering & Cross-Disciplinary Lenses

**Last updated:** December 25, 2026  
Documents `01`–`09` gathered external evidence: how OpenAI built Skydive, what 23+ recent research papers proved, what our live PC benchmarks measured, and where 40 open-source GUI agents failed.

This capstone document is our **single source of truth** for how we think about and build **AutoControl** from first principles—unifying **Human Intuition & Supervisory Factors**, **Rigorous Science (Markov Dynamics, Control Theory, Conformal Statistics)**, **Production Systems Engineering & Formal PLT**, and the **5 Cross-Cutting Real-World Perspectives** (Product Economics, Endpoint Infostealer/EDR Reality, Thermal-Acoustic Physics, Accessibility/I18N Safety, and Day-2 Drift) so that a 100% local, zero-API agent on a 6 GB laptop and standalone Android phone actually feels fast, trustworthy, quiet, and indispensable.

---

## The Unified Multi-Lens Convergence Table (At a Glance)

Every core design choice in AutoControl is admitted only when **intuition, science, engineering, and real-world product/physics constraints converge**:

| System Question | 1. Intuitive & Human Factors *(Cognition, Bainbridge, Horvitz)* | 2. Scientific Lens *(Markov Control, Shannon & Conformal Stats)* | 3. Systems Engineering & PLT *(OS Internals, Formal Methods)* | 4. Cross-Cutting Reality *(Product, Security, Physics, I18N)* |
| :--- | :--- | :--- | :--- | :--- |
| **How should it see & ground?** | **Landmarks + Foveal Gaze + Deictic Pointing** ("Put-That-There" cursor/selection anchor + 1:1 foveal zoom on tiny icons) | **Maximize Semantic Bits/Token** ($I(S_t; O_t)/\|O_t\|$) + **Split Conformal Calibration** over Guide clicks before trusting 4-bit `logprobs` | **Isolated COM MTA UIA** (`26 ms`, `IUIAutomation2` timeouts `250/400 ms`) + `156 ms` 1080p WinRT OCR → 720p WGC → `384×384` `ZoomClick` | **I18N & Icon-Only Safety:** Inspect `AutomationId`/ARIA + fail-closed (`hover` or confirm) on unlabeled icons in sensitive apps |
| **How should it think, act & sync?** | **Muscle Memory + Surprise Wakeup + Ghost Legibility** (no mousejacking, *but* `250 ms` HUD halo preserves situational awareness) | **4-Outcome Absorbing Markov Model** ($p_{\text{ok}}, p_{\text{stall}}, p_{\text{drift}}, p_{\text{cat}}$) + **Control Bandwidth** (never burst across async UI boundaries) | **6-Rung Escalation Ladder** + **Dynamic Per-Step GBNF Grammar** (0% syntax / `#id` errors) + **Statechart with single-writer `EpochPair`** | **Thermal-Acoustic Physics:** Rungs 1–3 keep RTX 4050 cool/silent so fans don't tank mic SNR; on battery, isolated `bin\cpu\llama-server.exe` `0.8B` AVX-512 keeps dGPU at `0 W` `D3cold` |
| **How should it remember?** | **Working Scratchpad + Private Filing Cabinet** (keep goal + constraints; never silently hoard private screen history on disk) | **$O(H)$ Fact-Preserving Compaction** + **Segment 1–2 Cache Parity** (verify Gated DeltaNet recurrent checkpoints vs. fresh pass) | **4-Segment KV-Cache-Aligned Prompt** + pinned `AuthLedger` + **RAM-Only Encrypted Ring Buffer ($M_t$)** (optional DPAPI/Keystore) | **Microsoft Recall / Infostealer Reality:** User NTFS ACLs don't stop user-mode infostealers → **zero plaintext SSD screenshots by default** |
| **How should it earn trust?** | **Mixed-Initiative Utility & Progressive Autonomy** (Guide Mode tutor, Reflex Power-Tool, or Bounded Async Delegation — never passive babysitting) | **Hard Barrier Certificates & Effect Typing** ($\forall t, \Phi_{\text{safe}} = 1$; risk-averse Horvitz utility threshold $\mathbb{E}[U(\text{act})] > \mathbb{E}[U(\text{ask})]$) | **GIL-Free `WM_INPUT` Raw Input + `RegisterHotKey` Watchdog** (immune to `LowLevelHooksTimeout` unhooking) + **Algebraic Effect Lattice** + **Saga Rollback** | **AV/EDR & Anti-Cheat Reality:** No `WH_KEYBOARD_LL` / PyInstaller RAT signature; auto-suspend on games/anti-cheat (`vgk`, `EAC`, `BEDaisy`) |
| **How do we ship & evolve?** | **Guide Mode First** (immediate zero-risk daily value for unfamiliar UIs + collects real click calibration data!) | **3-Tier Statistically Powered Eval** (10 smoke / 40–50 stratified real apps w/ McNemar CI & P95/P99 latency / 20 perturbation+security) | **Shared `spec/` + Tracing-JIT AEPs** (guarded macros that deoptimize cleanly to VLM on drift) + **Event-Sourced Offline Flight Recorder** | **Product Value-to-Friction Wedge:** Anchor on Guide Mode, batch chores, hands-busy control, and compiled macros (not 1-click toys!) |

---

## Part I — The Intuitive & Human-Factors Approach (Cognition, Collaboration & Supervisory Control)

### 1. Why Most AI Desktop Agents Feel "Clumsy, Possessed, and Exhausting"
Watching typical computer-use bots reveals four visceral HCI breakdowns:
1. **The Photographic Fallacy:** Staring at a full 1920×1080 screenshot from 10 feet away, writing an essay in CoT, and blindly poking `(734, 412)`. Humans never operate software like that.
2. **The "Possessed Mouse" Violation:** Yanking the user's physical cursor across the screen triggers an immediate fight-for-control reflex.
3. **Bainbridge's *Ironies of Automation* (1983) & Out-of-the-Loop Blindness:** The flip side of invisible automation is equally dangerous—if an agent silently mutates 6 controls via hidden UIA calls and then pops up *"Approve: Click Send?"*, the human has lost situational awareness and cannot safely judge what happened!
4. **Mackworth Vigilance Decrement & Approval Fatigue:** Humans are neurologically terrible at passively watching mostly-correct automation. After 5 harmless confirmations, **automation complacency** sets in and the user rubber-stamps the 6th catastrophic click.

### 2. Building Around Human Sensorimotor Loops & Collaborative Etiquette

* **Loop A — Compiled Habits (Zero Visual Effort):** Prefer direct OS/UIA invocation (`open`, `InvokePattern`, `ValuePattern.SetValue`, Android `Intent`s, `ACTION_SET_TEXT`) over physical cursor travel.
  * *Legibility rule (**Ghost Legibility**):* Even when executing invisibly without moving the mouse, flash a brief (`250 ms`), click-through **HUD halo + micro-label** (`Set "Subject" -> Clicked "Attach"`) so the user maintains effortless peripheral causality without feeling cursor tug.
* **Loop B — Landmarks, Foveal Gaze & Multimodal Deixis (*"Put-That-There"*, Bolt 1980):**
  * Give the model **named landmarks** (`#id` UIA, `@id` OCR), a low-cost **active-window glance** (720p), and a **1:1 foveal zoom** (`384×384` `ZoomClick`) on tiny icons.
  * On every Push-to-Talk summon (`Ctrl+Shift+Space`), automatically capture a **`DeicticAnchor`** (live cursor `(x, y)`, UIA control under cursor, and currently selected text/files). Now *"move **this** to **that** folder"* resolves spatial intent before the VLM runs a single token!
* **Loop C — Predictive Coding / Active Inference:** Run silent `System 1` (`think=OFF`) while expectations hold; wake `System 2` (`think=ON`) **only on surprise, stall, or semantic mismatch**.
* **Mixed-Initiative Supervisory Control (Horvitz 1999; Parasuraman, Sheridan & Wickens 2000):**
  * Autonomy varies across **4 stages** (*Acquisition → Analysis → Decision → Implementation*), not one crude toggle. High automation in Stages 1–2 (finding & highlighting) is always safe; Stage 4 scales per app and effect class.
  * Act only when the **Expected Utility of Acting** exceeds **Asking or Guiding**:
    $$\mathbb{E}[U(\text{act})] = P(\text{right}) \cdot B_{\text{saved}} - (1 - P(\text{right})) \cdot C_{\text{undo}} > \mathbb{E}[U(\text{ask})] = B_{\text{saved}} - C_{\text{interrupt}}$$
  * **Eliminate the Miserable Middle:** Pull workflows into either **(a) Reflex Power-Tool (< 1 s)** while the user actively drives, **(b) Guide Mode** (zero-risk visual tutor), or **(c) Bounded Async Delegation** (clear upfront contract → runs cleanly → reviewable summary + 1-click Undo)—never slow 25-second live babysitting.

---

## Part II — The Scientific Approach (Formal Dynamics, Control, Calibration & Statistical Rigor)

Intuition gives the right shape; **science models exact failure dynamics, exposes over-optimistic assumptions, and enforces statistically valid falsification.**

### 1. Formal Problem Formulation: Resource-Bounded Constrained-POMDP
$$\mathcal{M} = \langle \mathcal{S}, \mathcal{A}, \mathcal{O}, T, \Omega, \mathcal{C}_{\text{hw}}, \Phi_{\text{safe}} \rangle$$

* **Partial Delayed Observations:** True OS state $s_t$ includes off-screen scroll buffers, async AJAX/network state, clipboard, and filesystem; screenshots and UIA dumps are noisy projections $o_t \sim \Omega(\cdot \mid s_t)$ (`Screenshots Are Not State`).
* **Hard Hardware & Energy Envelope $\mathcal{C}_{\text{hw}}$:**
  $$\text{VRAM}(t) \le 5.4\text{ GB (PC)}, \quad \text{RAM}_{\text{host}}(t) \le 450\text{ MB (PC)} \;/\; 2.2\text{ GB (Phone)}, \quad \Delta t_{P50} \le 1.0\text{ s}, \quad \Delta t_{P95} \le 2.0\text{ s}$$
* **Hard Safety Invariant $\Phi_{\text{safe}}$ (Barrier Certificate, Not a Soft Reward):**
  $$\forall t \in [1..H], \quad \Phi_{\text{safe}}(s_t, a_t, \theta_t, \text{effect}(a_t)) = 1$$

---

### 2. Breaking the Compounding-Error Wall — The Honest 4-Outcome Markov Model
In an unverified $H$-step GUI trajectory with per-step accuracy $p \approx 0.85$ and $H = 12$, naive completion collapses: $P_{\text{naive}} = 0.85^{12} \approx \mathbf{14.2\%}$.

A naive recovery formula $p_{\text{eff}} = p' + (1-p') \cdot d \cdot r$ is **scientifically too optimistic** because it assumes i.i.d. steps and conflates **stall detection** with **correctness verification**. Deterministic screen-hash / UIA-diff checks detect **no-op stalls** ($s_{t+1} = s_t$) with high recall ($d_s \approx 0.95$), **but have $d_w \approx 0$ on silent wrong-branch transitions** ($s_{t+1} \ne s_t$, e.g., clicking *"Reply All"* instead of *"Reply"* or typing into the wrong search bar)!

Instead, model each step as a **4-outcome non-stationary Markov transition** ($p_{\text{ok}} + p_{\text{stall}} + p_{\text{drift}} + p_{\text{cat}} = 1$):
$$p_{\text{eff}}(s_t) = p_{\text{ok}}(s_t) + p_{\text{stall}}(s_t) \cdot d_s \cdot r_s(s_t) + p_{\text{drift}}(s_t) \cdot d_w \cdot r_w(s_t) \cdot \mathbb{I}(\text{reversible})$$

This reveals the **4 exact mathematical levers** that lift real-world reliability on 2B–4B local models:
1. **Horizon Compression ($H \to H'$):** Native OS/file primitives & compiled AEP macros slash $H = 12 \to H' = 5$.
2. **Discrete Grounding ($p_{\text{ok}} \uparrow$):** Batched UIA (`#id`), 1080p WinRT OCR (`@id`), GBNF-constrained decoding, and `ZoomClick` (`384×384`) lift per-step precision and eliminate invalid indices.
3. **Direction-Aware Postconditions ($d_w \uparrow$):** Don't merely check *whether pixels changed*—verify lightweight semantic postconditions (expected window title, URL domain, control focus, or file existence) plus post-action System 2 verification to catch silent wrong-branch drift ($p_{\text{drift}}$) while transitions are still reversible!
4. **Hard Barrier Containment ($p_{\text{cat}} \to 0$):** Irreversible errors cannot be left to model accuracy; they are bounded structurally by the deterministic Policy Shield & `Escrow` regardless of $p_{\text{ok}}$.

---

### 3. Tail Latency, Control Bandwidth & Channel Coding
* **Tail Latency Amplification (Queueing Theory):** Optimizing median latency hides user-perceived freezes. If any step has a 5% chance of hitting a P95 tail spike (COM UIA hang, GPU P8 wake, GC stall, System 2 escalation), then over $H'=6$ steps $P(\ge 1\text{ freeze}) = 1 - 0.95^6 = \mathbf{26.5\%}$ (and **46.0%** over 12 steps). Every perception and inference stage therefore enforces hard **circuit-breaker deadlines** (UIA $\le 150\text{–}250\text{ ms}$, OCR $\le 220\text{ ms}$, System 1 $\le 900\text{ ms}$) and tracks **P50/P95/P99**.
* **Continuous-Time Control Bandwidth (Preventing Phase-Lag Oscillation):** A desktop OS is a continuous-time asynchronous system (animations, toasts, AJAX lazy loads). When loop delay $\tau_{\text{loop}} \approx 0.6\text{–}1.5\text{ s}$ approaches transient UI lifetimes $T_{\text{ui}}$, open-loop bursts cause phase-lag misclicks. **Control rule:** Never stream multi-action bursts across asynchronous boundaries (window spawn, page navigation, modal open); burst *only* across deterministic synchronous steps (e.g., focus $\to$ set text $\to$ Tab).
* **Shannon Channel Coding (`BlinkAgent`):**
  $$\Delta t_{\text{VLM}} = \frac{N_{\text{in}}}{R_{\text{prefill}}} + \frac{N_{\text{out}}}{R_{\text{decode}}}$$
  Pruned UIA + OCR yields ~15× higher semantic information per input token than raw 1080p pixels; our 3-token line DSL (`click #14`) approaches the $\log_2(64) = 6\text{ bit}$ output lower bound (~30–60 ms on RTX 4050; ~300 ms on mobile NPU).

---

### 4. Epistemology & Split Conformal Uncertainty Calibration
* **Two Distinct Types of Uncertainty (Different Optimal Actions):**
  * **Epistemic Uncertainty** (blurry 16 px icon, unlabeled widget, off-screen list) $\to$ execute an **information-gathering action** (`ZoomClick`, `hover` for tooltip, `scroll`, `recall_history`).
  * **Aleatoric / Intent Ambiguity** (*"send the invoice to Raj"* with 2 Rajs / 3 PDFs) $\to$ **never guess; ask 1 concise disambiguating question**.
* **Why Raw 4-Bit `logprobs` Cannot Be Trusted Directly:** Instruction-tuned `Q4_K_M` 2B–4B VLMs exhibit substantial overconfidence (high Expected Calibration Error) on out-of-distribution UIs. During **Slice 2 (Guide Mode)**, we collect ~200 labeled clicks across real apps and fit **temperature scaling + Split Conformal Prediction quantile** $\hat{q}_{1-\alpha}$ so `ZoomClick` and confirmation triggers carry empirical risk guarantees rather than guessed thresholds.

---

### 5. Statistically Powered 3-Tier Evaluation & Falsifiable Hypotheses (`H1`–`H5`)
A 10-task suite alone is **statistically underpowered** (8/10 vs. 6/10 has overlapping 95% Wilson CIs `[49%, 94%]` vs. `[31%, 83%]`, $p \approx 0.63$) and invites **Goodhart's Law** overfitting on toy Notepad/Calculator tasks. We therefore split evaluation into **3 tiers**:

| Tier | Scope | Statistical & Engineering Role |
| :---: | :--- | :--- |
| **Tier A (Fast CI Smoke)** | 10 tasks (Notepad, Calc, Explorer, static HTML, tiny-icon zoom) | Runs on every commit: P50/P95/P99 latency, VRAM, RAM, Gated DeltaNet cache parity, zero-breakage checks. |
| **Tier B (Stratified Real-World)** | **40–50 tasks** (Win32, Brave React SPAs, VS Code/Discord Electron, PDFs, Office, batch file ops, multi-app handoffs) | Evaluates **H1–H4** using **paired McNemar's test** & 95% bootstrap CIs + Joules/task energy budget. |
| **Tier C (Perturbation & Red-Team)** | **20 tasks** (DPI flips, window resize, theme flip, sudden toast, slow loads + security suite `T1`–`T12`) | Evaluates distribution-shift robustness and **H5** zero-bypass security compliance. |

| ID | Falsifiable Hypothesis | Control vs. Treatment | Acceptance Criterion (Tier B / C) |
| :-: | :--- | :--- | :--- |
| **H1** | Batched MTA UIA + 1080p WinRT OCR outperforms 720p pixels-only on 4B/2B models in accuracy and P95 latency. | Pixels-only vs. UIA+OCR+720p | **≥ +20% click accuracy** (McNemar $p < 0.05$) & **≤ +160 ms** P50 perception overhead |
| **H2** | 4-segment KV/DeltaNet-aligned prompting cuts multi-turn prefill latency by ≥ 50% with exact output parity & zero constraint loss. | Naive sliding window vs. 4-segment + `AuthLedger` | **≥ 2× prefill speedup** on turns 3–10, **100% cache parity**, **0% constraint loss** |
| **H3** | Conformal-calibrated `ZoomClick` (`384×384`) rescues `<24 px` icon grounding on 2B/4B models. | Single-pass 720p vs. calibrated `ZoomClick` | **≥ +25% small-icon hit rate**, triggered on ≤ 25% of steps |
| **H4** | GBNF-constrained `System 1` (`think=OFF`) + drift/stall-triggered `System 2` (`think=ON`, budget 256) matches always-on CoT accuracy at < 40% latency. | Always `think=ON` vs. Dual System 1/2 | Within **±3% task success** at **≥ 2.5× lower P50/P95 step latency** & **0% DSL syntax errors** |
| **H5** | Clean-state target verification (`Escrow`) + multilingual/icon-aware Policy Shield + RAM-only `M_t` passes `T1`–`T12`. | Prompt-only safety vs. Layer 1–7 TCB | **0% unapproved execution** across `T1`–`T12` & **0 plaintext SSD screenshots** |

---

## Part III — The Systems Engineering & Formal PLT Approach

Science defines what *can* work; **production systems engineering and programming-language rigor prevent "Paper Soup", silent OS failures, and full-duplex concurrency bugs.**

### 1. Rule #1 — Microkernel TCB + Formal Statechart + Algebraic Effects

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> LISTENING: "PTT / Wake (core_epoch++)"
    OBSERVING --> LISTENING: "PTT Barge-In (core_epoch++)"
    SYS1_INFER --> LISTENING: "PTT Barge-In (core_epoch++)"
    EXECUTING --> LISTENING: "PTT Barge-In (core_epoch++)"
    SETTLE_VERIFY --> LISTENING: "PTT Barge-In (core_epoch++)"
    AWAIT_HUMAN --> LISTENING: "PTT Barge-In (core_epoch++)"
    LISTENING --> OBSERVING: "Clean Goal + DeicticAnchor"
    OBSERVING --> FAST_JIT: "AEP Macro Hit + Guards Pass"
    OBSERVING --> SYS1_INFER: "GBNF-Constrained System 1 (stream=false, logprobs)"
    FAST_JIT --> POLICY_CHECK: "Guarded Macro Step AST (EpochPair, gen)"
    FAST_JIT --> SYS1_INFER: "Guard Failed (Deoptimize to VLM)"
    SYS1_INFER --> POLICY_CHECK: "Typed Effect AST (EpochPair, gen)"
    POLICY_CHECK --> EXECUTING: "Allowed by (Mode x 5-Level Effect)"
    POLICY_CHECK --> AWAIT_HUMAN: "Irreversible or Unlabeled Icon post-600ms Hover"
    AWAIT_HUMAN --> EXECUTING: "3-Factor Physical Approve (matching EpochPair)"
    AWAIT_HUMAN --> IDLE: "Deny or Timeout"
    EXECUTING --> GUIDE_WAIT_CLICK: "Guide Mode mark (armed_state=4 + Shadow Click Query)"
    GUIDE_WAIT_CLICK --> OBSERVING: "Physical User Click (guide_click_seq++)"
    GUIDE_WAIT_CLICK --> LISTENING: "PTT Barge-In (core_epoch++)"
    GUIDE_WAIT_CLICK --> HALTED: "Watchdog Halt (watchdog_epoch++)"
    EXECUTING --> SETTLE_VERIFY: "Bounded Settle + Postcondition"
    SETTLE_VERIFY --> OBSERVING: "Next Step Needed"
    SETTLE_VERIFY --> SYS2_RECOVER: "Stall or Semantic Drift (Segment 4 Rubric, Slot 0 Preserved)"
    SYS2_RECOVER --> POLICY_CHECK: "Validated Recovery AST (EpochPair, gen)"
    SYS2_RECOVER --> AWAIT_HUMAN: "Stuck / Parse Fail / Escalate"
    SETTLE_VERIFY --> IDLE: "Verified Done"
    LISTENING --> HALTED: "Watchdog Halt (watchdog_epoch++)"
    SYS1_INFER --> HALTED: "Watchdog Halt (watchdog_epoch++)"
    EXECUTING --> HALTED: "Watchdog Halt (watchdog_epoch++ + KeyUp)"
    HALTED --> IDLE: "WT_EXECUTEONLYONCE Race-Free ResetEvent"
```

Five formal PLT/Systems principles baked into our **≤ 1,200 LOC core TCB**:
1. **Parse, Don't Validate — Dynamic Per-Step GBNF Constrained Decoding:** Pass a dynamically generated GBNF grammar on every `llama-server` System 1 call restricting valid verbs and live `#1..#N` / `@1..@M` bounds at token sampling. Syntactic schema failures and out-of-range widget hallucinations (`MALVA` #2 = 63%, #6 = 33%) drop to **0.0% by construction**!
2. **Algebraic Effect System (5-Level Lattice):** Every DSL action declares a static effect level (`PureRead < LocalEphemeral < InAppReversible < FsReversible < ExternalIrreversible`), mapped cleanly against `GUIDE` / `SMART_ASSIST` / `SCOPED_AUTO` so `POLICY_CHECK` gates every proposal from `SYS1_INFER`, `SYS2_RECOVER`, and `FAST_JIT`.
3. **Monotonic Generation IDs `(session_epoch, turn_gen)`:** Every barge-in, kill-switch trigger, or focus change atomically increments `session_epoch`. Any late System 2 recovery or delayed Approve click carrying a stale `(epoch, gen)` is atomically discarded at the Executor.
4. **Tracing-JIT Mental Model for AEPs (`ExecDroid`):** Treat the VLM as the *slow interpreter* and compiled macros as *JIT traces guarded by multi-modal UIA/window preconditions* (`AutomationId` + semantic `Name` + role). If an app updates and any guard fails, execution **deoptimizes smoothly back to the VLM interpreter** at that exact step!
5. **Saga Compensating Rollback (Beyond `UndoFS`):** Local file edits use Recycle Bin + `undo/` staging, while multi-step workflows run inside a **Saga Log** with explicit compensating rollback steps on partial failure (and in-app GUI edits are tracked as `AppUndoable (Ctrl+Z)`).

### 2. Rule #2 — Hardened Windows/COM Mechanics (Eliminating Silent OS Failure Modes)
* **GIL-Free `WM_INPUT` + `RegisterHotKey` + `100 Hz` `GetCursorPos()` Kill-Switch (No Python `WH_KEYBOARD_LL`):** Python GIL/GC pauses exceed `LowLevelHooksTimeout` (`~300–1000 ms`) and cause Windows to **silently unhook `WH_KEYBOARD_LL` without raising an error** (while also tripping AV keylogger heuristics). Running **Windows Raw Input (`WM_INPUT` `RIDEV_INPUTSINK`) + `RegisterHotKey` + `100 Hz` `GetCursorPos()` drift comparator** in an isolated `-S` watchdog process (`win32_watchdog.py`) is asynchronous, immune to silent unhooking, works seamlessly with laptop Precision Touchpads (`hDevice == NULL`) via 128-byte cache-line-split `WatchdogShm` (`armed_state == 1`) + `0x0A070C72` provenance, and enforces 3-factor UIA-immune physical click proof during `AWAIT_HUMAN`.
* **Isolated COM MTA Thread + `IUIAutomation2` Timeouts:** Never run UIA on PySide6's STA UI thread (COM deadlock risk), and never accept Windows's default `20,000 ms` `TransactionTimeout`. Clamp `ConnectionTimeout=250 ms` and `TransactionTimeout=400 ms` on a dedicated **MTA worker thread** behind a `250 ms` circuit breaker so a frozen window degrades cleanly to WGC + WinRT OCR.
* **Event-Sourced Ring-Buffer Flight Recorder & Offline Replay Simulator:** Capture redacted frame hashes, pruned UIA trees, prompt hashes, `logprobs`, Policy Shield verdicts, and executed inputs in memory (flushed on error/opt-in) so real Tuesday-afternoon bugs replay deterministically offline in milliseconds.

### 3. Rule #3 — The 6-Rung Deterministic-First Escalation Ladder
| Rung | Layer | Typical Latency | GPU / Power | When It Fires |
| :-: | :--- | :---: | :---: | :--- |
| **0** | **GIL-Free `WM_INPUT` Safety Reflex** | **< 10 ms** | 0 W | `Esc×2`, hardware mouse grab, voice `"stop"`, stale `(epoch, gen)`, TOCTOU mismatch |
| **1** | **Native OS / File / Tracing-JIT AEP** | **5 – 30 ms** | 0 W | `open <app/url>`, Recycle-Bin/Saga file ops, guarded AEP macro hit |
| **2** | **Programmatic UI-Tree Action** | **25 – 60 ms** | 0 W | `#id` supports Windows UIA `Invoke`/`SetValue` or Android `ACTION_SET_TEXT` (+ `250 ms` Ghost Legibility halo) |
| **3** | **Text-Only Affordance Pass** | **200 – 350 ms** | Low (CPU/780M `0.8B` on battery; LLM-only on AC) | Clear batched UIA + 1080p WinRT OCR targets (skips `mmproj` vision encode!) |
| **4** | **GBNF Visual System 1 (`think=OFF`) + Calibrated `ZoomClick`** | **550 – 900 ms** | RTX 4050 / Android JNI | Visual canvases, icon toolbars; conformal-calibrated `384×384` foveal crop when uncertainty exceeds $\hat{q}_{1-\alpha}$ |
| **5** | **System 2 (`think=ON`, budget 256) → Human HITL** | **1.5 – 2.5 s** | RTX 4050 / Android JNI | Fired *only* on 2-step stall, semantic drift postcondition failure, missing auth evidence, or committing approval |

### 4. Rule #4 — Data-Driven Cross-Platform Core (`spec/`)
```text
d:\PP\AutoControl\
├── spec/                           # Language-neutral contract shared by Windows & Android
│   ├── dsl_grammar.gbnf.tmpl       # Dynamic System 1 GBNF template + canonical AST vectors
│   ├── policy_rules.json           # Multilingual committing verbs, effect lattice, sensitive apps/paths
│   └── prompts/                    # Identical System 1 & System 2 prompt templates for Qwen3.5
├── autocontrol/                    # Phase 1: Windows Python 3.12 + GIL-free Raw Input watchdog
├── android/                        # Phase 2: Standalone Kotlin + llama.cpp JNI app
└── tests/                          # Unit, MALVA, T1-T12 security, replay simulator, Tier A/B/C eval
```

---

## Part IV — Five Cross-Cutting Perspectives That Decide Real-World Survival

### 1. Product Economics & Jobs-to-be-Done (Beating the "Day-3 Uninstall" Wall)
Every task faces the **Human Value-to-Friction Equation**:
$$\text{Net User Value} = \big(T_{\text{manual}} + E_{\text{cognitive}}\big) - \big(T_{\text{articulate}} + T_{\text{supervise}} + P(\text{error}) \cdot T_{\text{cleanup}}\big)$$
* **Where local GUI agents lose:** Trivial 1–3 click actions the user already knows (opening Calculator, pausing music).
* **Our High-ROI Product Wedge:**
  1. **Interactive "Guide Mode" (First-Class Product Feature!):** *"Where do I turn off hardware acceleration in Brave?"* Live visual highlights with **zero input injection, zero risk, and massive time savings**—plus free real-world conformal click calibration data.
  2. **Tedious Cross-App Batch Chores:** Renaming/filing 30 invoices from PDF contents, repetitive local form-fills, folder organization via Hybrid File/OCR tools.
  3. **Hands-Busy / Lean-Back / Accessibility Control:** Across-the-room PC control, one-handed Android operation, and users with RSI or motor impairments (10× higher Value-to-Friction ROI!).
  4. **One-Shot Teaching → Instant Compiled AEP Macros:** Turn recurring multi-step routines into `< 200 ms` guarded macros.

### 2. Real-World Endpoint Security, Infostealers & AV/EDR Reality
* **The Microsoft Recall / Infostealer Trap:** User-only NTFS ACLs on `%LOCALAPPDATA%\AutoControl\` do **not** protect plaintext screenshots from user-mode infostealers (Lumma/RedLine, malicious npm/pip postinstall scripts) running as the same Windows user. **Default rule:** `M_t` lives strictly in a **RAM-only encrypted ring buffer** (zeroed on exit, zero plaintext SSD screenshots by default); opt-in disk replay uses **Windows DPAPI (`CryptProtectData`) / Android Keystore (`EncryptedFile`)**.
* **AV/EDR & Anti-Cheat Heuristics:** Unsigned PyInstaller + `WH_KEYBOARD_LL` + `SendInput` + screen capture is a textbook `Trojan:Win32/Wacatac` signature. Replacing `WH_KEYBOARD_LL` with `WM_INPUT` + `RegisterHotKey`, using **Nuitka** native compilation (+ Authenticode signing for public builds), and auto-suspending whenever kernel anti-cheats (`vgk`, `EasyAntiCheat`, `BEDaisy`) or fullscreen games run prevents false positives and account flags.
* **Bystander Privacy & Platform ToS:** Never archive frames over banking, messaging, or password windows; default sensitive third-party platforms (banking, LinkedIn, WhatsApp anti-bot surfaces) to **Guide Mode** unless explicitly authorized.

### 3. Thermodynamics, Acoustics & Edge Power Physics
* **Coupled Thermal-Acoustic Feedback Loop:** Hammering the RTX 4050 at 80–100 W ramps twin laptop fans to 45–52 dBA in ~15 seconds—directly beside the pinned internal microphone array, degrading `Moonshine-Tiny` STT accuracy right when the user speaks! Keeping routine steps on Rungs 1–3 and providing a **Quiet Mode (`Qwen3.5-2B`)** preserves both silence and voice reliability.
* **Battery `D3cold` Preservation (Exploiting Ryzen 7 7840HS):** Waking the RTX 4050 on battery (even via `ggml-cuda.dll`/`nvcuda.dll` or NVML polling!) pulls ~15–50 W+ vs. **`~0 W` in ACPI `D3cold`**. Checking `GetSystemPowerStatus()` *before* NVML and launching **`bin\cpu\llama-server.exe`** (isolated folder with zero `ggml-cuda.dll`) running **`Qwen3.5-0.8B` text-only (~0.7 GB)** on **Ryzen 7 7840HS CPU AVX-512 (`-t 6`, 60–90+ tok/s)** over batched UIA + WinRT OCR leaves the RTX 4050 continuously asleep at `0 W`!
* **Mobile Energy Metric:** Optimize **Joules / completed task** (not peak `tok/s`) to stay below Android's 43°C thermal cliff.

### 4. Accessibility, Internationalization (I18N) & Fail-Closed Icon-Only Safety
* **Closing the English-Regex Fail-Open Hole:** English committing-verb filters (`delete`, `send`, `pay`, `Accept All`) silently fail open on localized UIs (`"Eliminar"`, `"हटाएं"`, `"送信"`) and icon-only buttons (trash/paper-plane icons with `Name=""`).
* **Mandatory Controls:** Store multilingual verb dictionaries in `spec/policy_rules.json`, inspect `AutomationId` / `viewIdResourceName` / `HelpText` / ARIA roles, and **fail closed on unlabeled icon-only buttons** inside sensitive apps (auto-`hover` + **`wait 600`** checking an `80 px` neighborhood for `ToolTip`/OCR text, or pop the visual Approve banner). Verify non-Latin / surrogate-pair per-codepoint Unicode behavior across Win32 and Electron apps.

### 5. Day-2 Ecosystem Drift & Clean Adapter Boundaries
* **UI Bit-Rot Survival:** Store multi-modal anchors (`AutomationId` + semantic `Name` + role + relative region) inside AEP macros—never brittle coordinates or DOM paths—with automatic Tracing-JIT deoptimization back to the VLM when apps update.
* **Model Swappability:** Isolate `Qwen3.5` formatting, thinking toggles, and `llama-server` HTTP/GBNF calls behind one narrow `BrainAdapter` interface so future small native full-duplex omni models or NPU runtimes drop in without touching the TCB, Statechart, Policy Shield, or OS drivers.

---

## Part V — Anti-Bloat Cut List & Vertical Build Sequence

### Explicit Anti-Bloat Cut List (Intentionally Excluded From v1.0)
* **CUT from v1.0:** Always-on open mic + complex WebRTC AEC (ship **Push-to-Talk `Ctrl+Shift+Space` + `DeicticAnchor`** first; add wake-word in v1.1).
* **CUT from v1.0:** Multi-agent swarms fighting over 6 GB VRAM — **one** model + deterministic Statechart/TCB wins.
* **CUT from v1.0:** External neural vision detectors (`OmniParser` YOLO + Florence-2) — MTA UIA (`26 ms`) + WinRT OCR (`156 ms`) uses **0 MB VRAM**.
* **CUT from v1.0:** Virtual-desktop Picture-in-Picture OS hooks — UIA `Invoke`/`SetValue` + `250 ms` Ghost Legibility halo + auto-dodging HUD delivers 90% of the benefit at 5% of the fragility.
* **CUT from v1.0:** Custom RL / LoRA fine-tuning — measure training-free `Qwen3.5-4B`/`2B`/`0.8B` on our Tier B benchmark first.

### "Brakes & Telemetry Before Engine" — 6 Testable Vertical Slices
1. **Slice 0 — Bare-Metal GPU, CPU `D3cold`, DeltaNet Cache & GBNF Calibration (45 min):**
   Install `bin\cuda\llama-server.exe` (+`cudart` zip) & `bin\cpu\llama-server.exe` with weights in `D:\Models\AutoControl\weights\`, load `Qwen3.5-4B` / `2B` (`Q4_K_M` + `BF16 mmproj`) + `0.8B` (battery AVX-512 `0 W` `D3cold` check), verify NVIDIA `Prefer No Sysmem Fallback`, measure P50/P95 prefill/decode ms, VRAM, RAM, GPU watts, **and pass the Gated DeltaNet Prefix-Cache Parity & `stream=false` `logprobs` + GBNF Grammar tests**.
2. **Slice 1 — Deterministic TCB, Statechart & Security Kernel:**
   Implement `spec/`, dynamic GBNF generator (`N_editable`, `fs`, Guide `mark`), Statechart with cache-line-split `EpochPair`, GIL-free **`WM_INPUT` + `RegisterHotKey` + `100 Hz` `GetCursorPos()` watchdog**, `0x0A070C72` provenance, forced modifier `KEYUP`, Algebraic Effect Lattice + multilingual/`600 ms` icon-probe Policy Shield, `AuthLedger`, RAM-only encrypted `M_t` ring buffer, Recycle-Bin + Saga rollback, Flight Recorder, and pass **`T1`, `T5`, `T7`, `T8`, `T9`, `T11`, `T12`** (see [11-system-and-subsystem-design.md](./11-system-and-subsystem-design.md)).
3. **Slice 2 — Eyes + First-Class "Guide Mode" HUD & Conformal Calibration:**
   Wire WGC (`WDA_EXCLUDEFROMCAPTURE`), isolated **COM MTA `IUIAutomation2`** (`250/400 ms` timeouts), `156 ms` 1080p WinRT OCR, `DeicticAnchor`, and the click-through PySide6 HUD (Guide highlights + `250 ms` Ghost Legibility halo). **Ship & use Guide Mode live** (zero input injection!) while collecting ~200 real clicks to fit **Split Conformal calibration** ($\hat{q}_{1-\alpha}$).
4. **Slice 3 — Hands + Mixed-Initiative Smart Assist Closed Loop:**
   Enable UIA `Invoke`/`SetValue` + Per-Monitor-DPI-v2 `SendInput`, atomic `(epoch, gen)` & TOCTOU `HWND` re-verification (`T2`), 2-step Loop Breaker + direction-aware postconditions, conformal-triggered `ZoomClick` (`384×384`), and physical-only Approve/Deny banners. Run full **Tier A/B/C** ablations (**H1–H5**).
5. **Slice 4 — Push-to-Talk Local Voice & Tracing-JIT Workflow Macros:**
   Add `sherpa-onnx` (`Moonshine-Tiny`, Bluetooth-safe internal mic filter + Quiet thermal guard) with live barge-in stop/redirect, plus guarded `ExecDroid`-style AEP macro recording with automatic VLM deoptimization.
6. **Slice 5 — Standalone On-Device Android App (`android/`):**
   Port `spec/` to Kotlin (`AccessibilityService` + `ACTION_SET_TEXT` + IME-inset guard + silent `takeScreenshot()` + `llama.cpp` KleidiAI/Vulkan JNI `Qwen3.5-2B`/`0.8B` + Android Keystore privacy + `sherpa-onnx` AAR + optional encrypted home-LAN PC offload).
