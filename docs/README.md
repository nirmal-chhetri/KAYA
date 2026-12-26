# AutoControl — Research and engineering documentation

**Slice 0 in progress · December 26, 2026 hardware review**

AutoControl is a proposed local computer-use assistant. The first Windows milestone is a read-only Guide that identifies a control, highlights it and waits for the person to act. Bounded assistance, voice, reusable workflows and standalone Android follow separate tests. No cloud inference is required.

The [hardware report](./12-slice0-hardware-feasibility-results.md) records eight groups of component probes on a Ryzen 7 7840HS and RTX 4050 Laptop. The [offline suite](./13-engineering-and-verification.md) checks resource arithmetic and a single-operation replay model. **Neither establishes integrated acceptance.** Continue bounded Slice 0 work and synthetic Slice 1 development. Keep live input disabled.

## What the laptop demonstrated

| Area | Reported result | Open decision |
|---|---|---|
| Inference | 4B CUDA at 53.8 tok/s and 0.8B CPU at 57.3 tok/s on different workloads | Reproduce the profiles under resource limits. The 2B alternative and 4,096-position CPU trial remain unverified. |
| Responsiveness | Warm visual prefill took 675.2 ms. Browser UIA and dense OCR exceeded their 40 ms and 175 ms goals. | Measure complete steps against 900 ms P50 and 1,800 ms P95. |
| Memory and power | Speech peaked at 294.0 MB. The CPU server used 976.6 MB at 8,192 positions. | Test the 450 MB host limit with speech active. Account for the server separately and verify GPU sleep independently. |
| Safety and accuracy | One callback took 75 µs. Four of five proposed targets were correct. | Run physical STOP tests and a separate grounding pilot. File and Documentation must never match by ID prefix. |

**Next step.** Verify a clean single-OpenCV install, read-only telemetry and bounded child cancellation before new inference trials. The full [slice order](./11-system-and-subsystem-design.md) governs promotion.

## Where to start

| If you are working on | Read | Decision it owns |
|---|---|---|
| Coding or reviewing a change | [13 · Verification](./13-engineering-and-verification.md) and local `AGENTS.md` when present | Minimal context, fixtures, reproducible checks and cost measurement |
| Implementation | [11 · System and subsystem design](./11-system-and-subsystem-design.md) | Runtime contracts, process ownership, data structures and slice order |
| Permissions and privacy | [05 · Safety and security](./05-safety-and-security.md) | Hard denials, grants, STOP, recovery and T1–T12 |
| Architecture | [06 · Architecture blueprint](./06-architecture-blueprint.md) | State transitions, operator boundaries and action vocabulary |
| Regression testing | [07 · Risk register](./07-blind-spots-and-mitigations.md) | Forty findings with concrete cases, including ten P0 decisions |
| Feasibility | [08 · Engineering playbook](./08-bottleneck-solutions.md) | Model launches, memory accounting and component experiments |
| Evaluation | [10 · Methodology](./10-methodology-intuitive-scientific-engineering.md) | Metrics, paired trials, holdouts and H1–H5 |

When a research example conflicts with a release requirement, follow the safety boundary and hold the affected capability until the conflict is resolved. An approval cannot override a hard denial. No measured speedup can compensate for an unauthorized effect.

## Evidence and background

| Chapter | Scope |
|---|---|
| [01 · Skydive research](./01-research-openai-skydive.md) | Published behavior, comparative metrics and unknown implementation details |
| [02 · Literature review](./02-literature-review.md) | The original 17 core papers and 16 related studies, with limits on applying their results |
| [03 · Hardware and models](./03-hardware-and-models.md) | Laptop readings, desktop and mobile candidate profiles, file sizes and resident budgets |
| [04 · Windows and Android interfaces](./04-os-internals-windows-android.md) | OS constraints, permission boundaries and supported deployment |
| [09 · Competitive landscape](./09-competitive-landscape-and-real-world-failures.md) | Eleven published failure patterns translated into regression scenarios |

## What changed after review

* **Authority and recovery.** Validate one complete proposal and allow at most one effect per fresh observation. Check the exact target at dispatch. Reconcile ambiguous results before further action. A late reply cannot authorize a retry.
* **Observation.** Scope collection before reading. Keep uncertain inspections isolated. Browser route history, missing password indicators and successful capture cannot certify safety.
* **Model and hardware.** Keep Flash Attention and KV types compatible. Count actual image positions for each request. The single 882-token result cannot set a universal 720p budget. Separate server working set, host cap, private commit and GPU residency.
* **Grammar and input.** Generate eligible IDs from real observation sets. Test the width-one projection and full DPI transform. Keep combined click-and-type disabled. A stop transcript matcher and a working live listener require different tests.
* **Delivery.** Establish feasibility and contracts before Guide, then test one reversible effect. Evaluate PTT, optional keyword spotting, recall and macros independently. Android has its own policy, lifecycle and distribution decision.

## First acceptance scenario

Keep three outcomes separate. In Guide, highlighting a consenting settings toggle must never inject input. In a later effectful fixture, replace the target or lose a detector before release and require zero submissions. In a separate valid run, delay confirmation after submission and require one submission with no retry. In every run, STOP preempts new work. The offline scenarios in [13](./13-engineering-and-verification.md) exercise decision logic only.

Use the risk IDs in chapter 07 and test IDs in chapter 05 in each evidence record. Record build hashes, fixtures, denominators, failures, unavailable features and resource peaks. Keep raw personal content out of routine traces.
