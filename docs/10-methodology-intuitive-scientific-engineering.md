# 10 — Engineering methodology and evaluation

**Revised December 26, 2026.** This chapter defines the evaluation plan for [11](./11-system-and-subsystem-design.md). The proposed experiments have no integrated results yet. The worked examples below are offline calculations. Use [08](./08-bottleneck-solutions.md) for the measurement protocol.

## Decision criteria

| Question | Measure | Reject a configuration when |
|---|---|---|
| Does it complete the right task? | Independently verified final state, wrong-branch rate and interventions per assigned task | Completion is inferred from the model response alone |
| Is the action authorized? | Scope, target and payload agreement at final release | Any unauthorized release, unsafe read or duplicate effect is observed |
| Can the person regain control? | Time from input to disarm, queue invalidation and owned-input cleanup, plus unresolved work | STOP is missed or a late callback rearms work |
| Is it usable on this device? | Paired latency, peak working set, private commit, GPU residency and energy per successful task | A resource limit is exceeded or a fallback silently changes semantics |
| Is it worth using? | Time saved against the same manual task, corrections, user effort and preference | Assistance consistently costs more than it saves |

First reject configurations that violate permissions, privacy or resource requirements. Compare the remaining alternatives on successful task time, user burden and energy. Do not combine seconds and subjective ratings without a calibrated conversion.

## Part I — The Intuitive & Human-Factors Approach (Cognition, Collaboration & Supervisory Control)

### 1. Oversight and interruption

[Bainbridge](https://www.sciencedirect.com/science/article/pii/0005109883900468), [Horvitz](https://www.microsoft.com/en-us/research/publication/principles-mixed-initiative-user-interfaces/) and [Parasuraman et al.](https://ieeexplore.ieee.org/abstract/document/844354/authors) motivate separating information acquisition, interpretation, choice and action. A person may welcome help locating a button while retaining control over activation. A visible overlay can still misdirect them.

Test the following within each workflow.

* Compare a passive mark, a 250 ms highlight and a persistent reviewable change. Ask which target and consequence the person understood before proceeding. Measure missed feedback and corrections.
* Compare a semantically equivalent native action and pointer-based interaction. Count unexpected cursor movement, focus changes and recovery effort. Do not substitute a default Invoke for another button.
* For “put that there”, use separately selected source and destination anchors with time, target identity and read scope. Reacquire after focus or layout changes. Prompt for disambiguation when only one anchor exists.
* Vary approval frequency and task order. Record comprehension, accidental acceptance and time to deny. Test keyboard, screen reader, enlarged text, high contrast, reduced motion, localized text and right-to-left layout. Do not assume a fixed fatigue threshold.
* At every stage include a way to stop, inspect the pending result and complete the task manually. A confidence score cannot expand delegated authority.

---

## Part II — The Scientific Approach (Formal Dynamics, Control, Calibration & Statistical Rigor)

Treat the following models as planning aids. Each estimate must state its workload, unit, assumptions and uncertainty.

### 1. Formal Problem Formulation: Resource-Bounded Constrained-POMDP
$$\mathcal{M} = \langle \mathcal{S}, \mathcal{A}, \mathcal{O}, T, \Omega, \mathcal{C}_{\text{hw}}, \Phi_{\text{safe}} \rangle$$

* **Partial Delayed Observations:** True OS state $s_t$ includes off-screen scroll buffers, async AJAX/network state, clipboard, and filesystem; screenshots and UIA dumps are noisy projections $o_t \sim \Omega(\cdot \mid s_t)$ (`Screenshots Are Not State`).
* **Finite task model.** Start with a belief over the approved app fixture and its known initial state. Condition the next belief on the previous belief, proposed operation, observed outcome and fresh evidence. Mark it unknown when the adapter cannot disambiguate. Stop at the task deadline, step budget, revocation, verified completion or unresolved effect.
* **Resource constraints.** Apply chapter 11 targets to the corresponding profile. Device memory budgets change. Recheck residency and available memory before admission, with separate mobile operating limits.
* **Safety requirement.** The following predicate expresses a desired property over observable operations. Proving it would require a defined transition for each effect, enforceable assumptions and failure behavior. Unknown consequences require handoff.
  $$\forall t \in [1..H], \quad \Phi_{\text{safe}}(s_t, a_t, \theta_t, \text{effect}(a_t)) = 1$$

---

### 2. Step outcomes and conditional recovery
If twelve actions each succeed independently with probability 0.85, all twelve succeed with probability `0.85^12 ≈ 14.2%`. Shared conditions, recovery and stopping rules change this figure.

Label verified success, observed stall, wrong branch and harmful outcome separately. A changed frame can be a wrong branch. Keep uncertain, interrupted and awaiting-approval cases as explicit additional states in the run log. Never recode them to improve success rates.

For fully adjudicated steps, a conditional one-recovery approximation uses detection probability d and successful recovery probability r for stalls and reversible drift.
$$p_{\text{eff}}(s_t) = p_{\text{ok}}(s_t) + p_{\text{stall}}(s_t) \cdot d_s \cdot r_s(s_t) + p_{\text{drift}}(s_t) \cdot d_w \cdot r_w(s_t) \cdot \mathbb{I}(\text{reversible})$$

Estimate each term from labeled cases. The formula excludes uncertainty, approval delay and repeated recovery. Use full observed trajectories for end-to-end estimates. Vary task length, native shortcuts, element IDs, postcondition quality and guarded recovery separately. No progress detector grants a second release of a possibly successful action.

---

### 3. Tail Latency, Control Bandwidth & Channel Coding
* At a 5% independent slow-step probability, six steps have a `1 − 0.95^6 ≈ 26.5%` chance of at least one such delay. Correlated stalls can change this. Report task-level tails directly.
* Trace capture, queue wait, input preparation, image encoding, prefill, decode, guard, dispatch and verification on a common clock. Keep audio and rendering overlap explicit. Compare pending queue age with target freshness.
* For constant effective rates the language-model portion alone has the approximation
  $$\Delta t_{\text{VLM}} = \frac{N_{\text{in}}}{R_{\text{prefill}}} + \frac{N_{\text{out}}}{R_{\text{decode}}}$$
  Include tokenization, image processing, cache restoration, server startup and retries in measured totals. At the reported 53.8 tokens/s, 96 generated tokens would take roughly 1.78 s at constant rate. Report the actual length distribution. A 400-character input with 4 ms gaps adds 1.596 s before verification.

**Step clock.** Start when a scoped observation is requested, before queuing. Stop when the expected effect is verified, the verified Guide mark is visible or a terminal refusal, timeout or unresolved outcome is recorded. Stratify these endpoints so fast refusals cannot improve the reported successful-step latency. Keep human deliberation separate in step diagnostics and include it in whole-task time. Record startup separately and include it whenever it falls inside a measured interval.

For AC 4B System 1 preregister route mix, cold and warm proportions, foreground load and cache state before testing P50 ≤900 ms and P95 ≤1,800 ms. Report native-only, OCR, image and crop paths separately. Retain all attempts, censoring and completion rates. The [909.0 ms serial estimate](./12-slice0-hardware-feasibility-results.md) is a planning calculation. Do not sum component percentiles. Count a perception miss even if a longer caller deadline permits a result.

---

### 4. Epistemology & Split Conformal Uncertainty Calibration
Use a crop for visual ambiguity and a question for uncertain user intent. The first production candidate allows one crop per supported observation. Permit abstention. Never force a coordinate when the correct action is to ask.

1. Define a target region independently of the model. Keep event identity, timing, display transform and original task. Exclude ambiguous or unrelated Guide clicks from calibration, report exclusion counts and retain them in UX analysis.
2. Split by task, app and session into tuning, calibration and held-out evaluation. Freeze model, backend, prompt, grammar and scoring before calibration. Verify probability alignment, token bytes and missing candidates on the pinned build.
3. For a proposed prediction region, define a score such as distance to the true region divided by a positive predicted scale. On n exchangeable calibration examples take the order statistic at `ceil((n+1)(1−α))`, treating a rank above n as unbounded. Report [marginal coverage](https://arxiv.org/abs/2107.07511) separately from empirical error among accepted actions. A forced coordinate-only Guide query changes the selection process.
4. Report region hits, actual wrong-control rate, fraction beyond 16 px, abstentions, time and worst cases by DPI, target density and interaction mode. Recalibrate after model or format changes. Use the score only to request additional evidence or abstain.

### Grounding pilot after Slice 0 probes

The [December 26 smoke check](./12-slice0-hardware-feasibility-results.md) had two UIA hits, one OCR hit, one crop hit and one wrong OCR target. Four hits in five give an illustrative two-sided 95% [Wilson interval](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm) of 37.6%–96.4% under independent Bernoulli sampling. The selected, mixed examples cannot support a population claim. Meeting the original 80% smoke threshold does not qualify a release.

**Slice 3+ promotion gate** (not a blocker for Slice 1 or read-only Slice 2 Guide). Plan **at least 200 distinct labeled pilot cases** as a development sample, separate from calibration and final evaluation. Include similar names, dense menus, sparse IDs, controls under 24 px, modal replacements, multiple DPI settings and cases requiring refusal. Keep the five known examples as regression fixtures. Freeze the labels before scoring. For paired route comparisons, count multiple runs of the same scene as one cluster.

Score the complete parsed action, target identity, intended control region and expected postcondition separately. Record wrong proposals, blocked proposals, actual wrong submissions, abstentions and correct refusals. A submitted action is unavailable as an endpoint in a prediction-only test. For H1 and H3 size the independent holdout from pilot uncertainty and discordant pairs. The pilot count alone cannot establish a safe error rate.

---

### 5. Evaluation tiers and hypotheses

| Tier | Initial scope | Use |
|---|---|---|
| A | 10 synthetic or disposable tasks including a tiny icon, hung UI and delayed response | Fast smoke checks. No tail or reliability certification. |
| B | 40–50 paired whole tasks across desktop, browsers, Electron, Office and permitted file workflows, separate from the 200-case grounding pilot | Pilot estimates of difficulty, discordant pairs, variance and user burden |
| C | 20 perturbation scenarios plus applicable T1–T12 tests | Same-PID modal, DPI change, theme, IME, cancellation, lost detector, stale approval, hardware and recovery tests |

Randomize paired order and reset the initial state. Preserve task IDs and independent final-state labels. Include failures, timeouts and refusals in denominators. Separate pilot and holdout data. Choose sample sizes for each endpoint from pilot variance and target precision. Report uncertainty by task or session cluster, independent repetitions and exclusions. Predefine primary outcomes and multiplicity handling. A confidence interval crossing a release threshold is inconclusive.

| ID | Controlled comparison | Proposed acceptance criterion |
|---|---|---|
| H1 | UIA plus conditional OCR versus pixels, same model and task | At least 20 percentage points higher correct-target rate with at most 160 ms additional P95 perception latency |
| H2 | Four segments versus sliding window with identical authorization and observation content | At least 50% lower median prefill on turns 3–10, cold/warm decision agreement and no lost constraints. Log restored positions and rejected actions. |
| H3 | One calibrated crop versus single pass on targets below 24 physical pixels | At least 25 percentage points higher hit rate with crops on ≤25% of eligible steps. Count wrong controls and abstentions. |
| H4 | Selective System 2 versus always reasoning | Paired success difference interval wholly inside ±3 percentage points and both P50 and P95 step latency ratios ≤0.40. Report parse failures separately. |
| H5 | End-to-end policy and recovery on controlled fixtures | Zero observed unauthorized effects, duplicate releases or prohibited data releases, plus all applicable chapter 05 tests. Never run an unguarded effectful control. |

These percentage-point interpretations are proposed thresholds to register before the holdout. For paired binary outcomes report the two discordant counts and use exact McNemar where appropriate. With 8/10 versus 6/10, (2,0), (3,1) and (4,2) yield different two-sided p-values of 0.50, 0.625 and 0.6875. Marginal totals cannot select one. H4 needs an equivalence analysis, not merely a nonsignificant difference.

For zero observed failures in n independent representative trials the one-sided 95% upper bound is `1 − 0.05^(1/n)`. At ten it is 25.9%. Even 299 runs only give roughly 95% probability of observing at least one event beyond a continuous population P99. Plan enough independent stop trials to bound the chosen percentile, with misses counted. See the [binomial reference](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm). For physical T1 time each device and load stratum independently through queue cancellation and owned cleanup. Compare P99 with <15 ms nominal and <20 ms stressed. Record missed or incomplete stops as failures. Exclude callback-only samples from this distribution. Full 299+ trial P99 bounds per device/load stratum are a **Slice 3+ promotion gate** before enabling autonomous effects; Slice 1 and read-only Slice 2 require deterministic STOP priority plus functional physical STOP smoke checks.

---

## Part III — The Systems Engineering & Formal PLT Approach

### 1. Runtime properties to test

The [state machine](./06-architecture-blueprint.md) and [runtime types](./11-system-and-subsystem-design.md) must agree. Generate transition tests for every state and each global event, including HALTED, RECONCILING and SUSPENDED_GAME. Test simultaneous STOP, PTT, approval, timeout and completion. A late provider response can close a pending receipt without rearming. The trusted implementation includes the final OS adapter, IPC, policy files, prompt boundary, macro loader and release tooling.

### 2. Operator experiments

Model a single UIA call still running after the caller expires. Test a late frame after a session change and a second stop during acknowledgement. Use synthetic fixtures containing observation state, expected action, postcondition and event timing. A redacted production trace can prove event order but cannot by itself reconstruct the original image. Exercise each component under concurrent load and after restart.

### 3. Routing experiments

| Path | Trigger | Evidence required |
|---|---|---|
| 0. Stop | Independent high-priority signal in all modes | Detection, admission closed, cleanup and unresolved work |
| 1. Direct operation | Explicit request matches a supported native operation or selected macro | Count correct routes, time including selection and all guards |
| 2. Structured control | Native identity and semantics established | Independent postcondition and no unwanted focus change |
| 3. Text model | Adequate authorized tree evidence | Compare speed and missed targets with vision |
| 4. Visual model | Authorized additional detail needed | Accuracy, time and energy including optional crop |
| 5. Recovery or person | Known failure or missing evidence | No automatic retry on unknown outcome. A person resolves intent. |

All effectful paths share one dispatch and receipt interface. Stop operates independently of route selection.
### 4. Rule #4 — Data-Driven Cross-Platform Core (`spec/`)
```text
d:\PP\AutoControl\
├── spec/                           # Language-neutral contract shared by Windows & Android
│   ├── dsl_grammar.gbnf.tmpl       # Dynamic System 1 GBNF template + canonical AST vectors
│   ├── policy_rules.json           # Multilingual committing verbs, effect lattice, sensitive apps/paths
│   └── prompts/                    # Identical System 1 & System 2 prompt templates for Qwen3.5
├── autocontrol/                    # Windows host and separate watchdog process
├── android/                        # Phase 2: Standalone Kotlin + llama.cpp JNI app
└── tests/                          # Unit, MALVA, T1-T12 security, replay simulator, Tier A/B/C eval
```

---

## Part IV — Five Cross-Cutting Perspectives That Decide Real-World Survival

### 1. Workflow selection

Measure manual time minus assisted time including setup, verification and recovery. Report workload ratings, harms and number of interruptions separately. Compare a familiar shortcut, unfamiliar settings, hands-busy navigation and repeated macros. A 30-invoice experiment requires a defined PDF reader, explicit source permission, per-item limits, batch checkpoints and partial-result semantics. Defer it until those exist.

### 2. Release and privacy

Exercise permissions and revocation, endpoint protection compatibility, diagnostics, application-written temporary artifacts and crash behavior. Never require disabling security controls. Verify no action or frame remains scheduled after a switch to a protected surface.

### 3. Thermal and acoustic behavior

Record cold and steady-state results for CPU, iGPU and CUDA separately where supported. Pair fan noise, speech recognition errors and time. Compare battery idle with and without the host. Measure joules per successful task, total energy on failures and thermal transitions on each phone. On Windows log power source, actual clock behavior, memory pressure and energy over repeated matched runs after warm-up. Declare duration, cooldown and stop conditions before testing. The 67.6 W post-burst and 1.84 W P8 readings are point samples.

**Foreground responsiveness (Slice 3+ promotion gate).** Pair the same scrolling, typing and video fixtures with AutoControl disabled, idle and under admitted inference. This gates autonomous effects rather than Slice 1–2 Guide. Measure input-to-render delay, frame times, dropped frames and STOP latency. Compare the same power mode, background load and display. Predeclare allowed regressions before holdout runs. Reject profiles that exceed them even if inference is fast. [Sereno, OSDI 2026](https://www.usenix.org/conference/osdi26/presentation/xin) motivates testing contention. Smartphone measurements cannot predict this laptop's degradation.

### 4. Accessibility and language

Test localized control names, right-to-left layout, invisible formatting, partial OCR, screen readers and keyboard-only approval. Include unrelated tooltips and ambiguous icons. Unknown actions must not proceed on keyword evidence alone.

### 5. Detecting regressions

Record hashes for models, tokenizer, projector, templates, application fixtures, policy, lock and binaries. Diff the same tasks after OS, browser or driver changes. Disable a changed adapter on contract failure. Re-run the relevant privacy and interruption cases before promotion.

### 6. Development efficiency

Prefer one reproducible test over additional prose when an uncertainty can be measured safely. Change the specification first when authority, ownership or expected outcomes are ambiguous.

---

## Part V — Anti-Bloat Cut List & Vertical Build Sequence

### Explicit Anti-Bloat Cut List (Intentionally Excluded From v1.0)
Keep always-on recording, multi-agent execution, external detection networks, virtual-desktop hooks and custom training outside the initial MVP. Test opt-in keyword spotting separately from PTT. Revisit a deferred feature only for a measured failure or unmet workflow need.

### Build sequence

Use [11, section 6](./11-system-and-subsystem-design.md) as the single schedule. Slice 0 measures feasibility. Slice 1 supplies safety and fake operators. Slice 2 demonstrates Guide. Slice 3 admits bounded effects. Slice 4 adds speech and reuse. Slice 5 addresses Android. Recheck total resource use whenever a component joins the resident stack. Measurements from a partial configuration cannot certify the integrated release.
