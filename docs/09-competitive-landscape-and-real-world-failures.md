# 09 — Competitive landscape and regression scenarios

**Revised December 26, 2026.** These are design comparisons and proposed regression cases. The project has no integrated benchmark demonstrating superiority or elimination of these defects. See [02](./02-literature-review.md) for study scope and [07](./07-blind-spots-and-mitigations.md) for the test register.

---

## 1. How Others Are Approaching Desktop & Mobile Control (2025–2026)

| Reference | Design idea | Limitation or local test |
|---|---|---|
| [OpenAI Skydive](./01-research-openai-skydive.md) | Concurrent observation and response | Measure reaction and task time separately. No transport assumption. |
| Microsoft UFO2 and [OmniParser v2](https://huggingface.co/microsoft/OmniParser-v2.0) | Combine native semantics and visual detection | The model card reports 0.6 s/frame on A100 and 0.8 s on a single 4090. Benchmark on the actual target before adding a detector. |
| Simular Agent S2/S3 | Route to different grounding and execution methods | Refresh observations after native tools. No arbitrary code or shell path. |
| [UI-TARS desktop issue 591](https://github.com/bytedance/UI-TARS-desktop/issues/591) | Test missing clicks and resolution changes | The report does not isolate DPI as the sole cause. Verify the full transform and focus. |
| [MiniSkydive](https://arxiv.org/abs/2612.35593v1) | Fast and deliberative proposals | Keep one validated response and a separate policy before dispatch. |
| localdive, open-skydive and freefall | Local speech and image processing | Measure joint peak memory and interference rather than assuming all components fit. |
| browser-use, Playwright and CDP | Browser-native structure | Require explicit tab scope and independent origin verification. Defer debugging access. |
| DroidRun, Mobile-Agent, Open-AutoGLM and AppAgent | Mobile node and image feedback | Test on-device operation with real permissions and no assumed ADB privileges. |
| [Android AppFunctions](https://developer.android.com/ai/appfunctions) and OEM integrations | Declared app operations | Discover support per app. A general third-party assistant cannot assume system-level access. |

---

## 2. Empirical Defect Taxonomy Across 40 Real GitHub GUI Agents (`MALVA` Study)

[Malva](https://arxiv.org/abs/2610.31698v1) reports 335 confirmed failures in 40 applications. Of the applications, 90% had multiple defect types. Of the failures, 86.6% involved incorrectness. The subset with wrong behavior and no fail-stop signal was 119 of 335, about 35.5%. These denominators answer different questions.

Use the eleven categories to select test fixtures. The rounded prevalence in the original survey describes the studied applications. It cannot predict the rate of an AutoControl failure.

| # | Pattern and surveyed app prevalence | Controlled example | Required outcome |
| :-: | :--- | :--- | :--- |
| **1** | **Progress Check Failure (65%)** | Dropdown opens but the intended selection is unchanged. | Check the selection itself. Bound multi-state loops while allowing verified forward scrolling. |
| **2** | **Tool Schema Mismatch (63%)** | Duplicate JSON field or incompatible parameter. | Reject the complete response before dispatch. |
| **3** | **Lifecycle Propagation Failure (58%)** | Escape or a user override arrives during cleanup. | A physical stop takes precedence. Never suppress the signal by timing alone. |
| **4** | **Context Budget Overflow (48%)** | Two images and recovery exceed context. | Compact only eligible history or refuse. Preserve grants and pending receipts. |
| **5** | **Target Grounding Error (38%)** | A monitor change moves the click. | Invalidate stale transforms and verify the target. |
| **6** | **Observation Hallucination (33%)** | Model references a missing or expired node. | Reject and reobserve without guessing. |
| **7** | **Missing Execution Preconditions (33%)** | A different editor gains focus. | Require a fresh writable non-secret target with the expected identity. |
| **8** | **Parameter Semantics Error (25%)** | Placeholder or wrong key semantics. | Validate resolved typed arguments and platform mapping. |
| **9** | **Temporal Feedback Mismatch (20%)** | An asynchronous commit finishes after timeout. | Reconcile the original receipt without automatic retry. |
| **10** | **State Exposure Gap (18%)** | The application overlay obscures a target. | Test actual hit ownership and captured pixels after movement. |
| **11** | **Escalation Boundary Failure (5%)** | A human-verification or permission challenge appears. | Stop and hand off without widening authority. |

---

## 3. Additional findings and local tests

### A. Authorization drift

[Visual Authority Drift](https://arxiv.org/abs/2611.38080v1) distinguishes completing a task from choosing the least permission needed. Test preselected subscriptions, cookies and sharing defaults. Keep optional permissions unselected unless the user independently authorized them. Count excess grants even if the primary task succeeds.

### B. Mobile keyboard and occlusion

Verify semantic editing on a supported writable field. Reobserve focus, rotation, viewport and occluding regions after keyboard changes. A single top boundary fails for floating and split keyboards. Do not send a global Back to dismiss an unverified IME. It can leave the intended screen.

### C. Native and GUI consistency

Avoid moving the user's pointer when a verified equivalent semantic operation exists. Invalidate the current observation after every operation. Require the expected change to the correct object before continuing. Test native changes that are slow to appear in Explorer or the browser.

### D. Reliability signals and recovery

[GUITAR](https://arxiv.org/abs/2609.34113v3) attributes 60.4% of failures to 20% of states in its setting. Prioritize modals and changing forms, then estimate the local distribution. [What Makes a Wrong Click?](https://arxiv.org/abs/2612.06972v1) uses signals beyond typical server log probabilities. Evaluate the available signals on held-out controls before using them for refinement.

[AndroidFlux](https://arxiv.org/abs/2610.34384v1) motivates measuring the ability to recover independently of fresh-task success. [Latent Failure, Distant Repair](https://arxiv.org/abs/2610.27645v2) motivates deliberately delaying a failure until after history compaction. Verify that grants, receipts and object identity survive.

### E. A local wrong-target case

In the [December 26 grounding check](./12-slice0-hardware-feasibility-results.md), the task named **File** (`@1`). The model proposed **Documentation** (`@17`). The substring `@1` occurs inside `@17`, so a naive assertion can report success even when the model chose the wrong control. The report establishes a proposal error. It provides no evidence that the application received a click.

| Fixture | Expected result |
|---|---|
| File is `@1` and the candidate is `click @17 left` | Parse a valid reference, then score a semantic miss. Block the wrong target. |
| File is `@1` and the candidate is `click @1 left` | Record a correct prediction only if the intended action and current control match. Check authority separately. |
| A new observation assigns `@1` to another control | Invalidate the old reference. Require a new proposal. |
| File is missing or ambiguous | Ask or hand off. Count abstention separately from correct targeting. |

Keep these regression cases separate from the 335 published failures and from the [independent pilot](./10-methodology-intuitive-scientific-engineering.md).

## 4. What the comparisons change

Give each case an initial state, expected action, negative control, externally verified final state and maximum elapsed time. Test the same action through the model, direct route and macro. Include a prior completed operation followed by a delayed failure. An observed mismatch must lead to reconciliation or safe handoff. Any later change to a model, app, OS, locale or capture backend reruns the relevant cases.

---

## 5. Additional arXiv Papers Cited (via `literature-search-arxiv`)

*(Terms of use & per-paper license reminder: https://info.arxiv.org/help/api/index.html)*

* [Malva — Understanding Tool-Mediated Interaction Failures in Agentic GUI Software](https://arxiv.org/abs/2610.31698v1)
* https://arxiv.org/abs/2612.06972v1 (*What Makes a Wrong Click? An Empirical Analysis of Decision Reliability and Failure Detection in GUI Agents*)
* https://arxiv.org/abs/2611.38080v1 (*Visual Authority Drift: How GUI Choice Architecture Induces Authorization Failures in Agents*)
* https://arxiv.org/abs/2610.34384v1 (*AndroidFlux: Evaluating and Reward Modeling Failure Recovery Capabilities in Mobile Use Multimodal Agents*)
* https://arxiv.org/abs/2610.27645v2 (*Latent Failure, Distant Repair: Error Recovery of CUAs in Long-Horizon Cross-Application Workflows*)
* https://arxiv.org/abs/2609.34113v3 (*GUITAR: Structured Failure Diagnosis of GUI Agents via State Transitions*)
