# 02 — Literature review and transfer to AutoControl

**Revised December 26, 2026.** The original literature survey covered 17 papers. This chapter also indexes 16 supporting sources from the security and failure-analysis chapters. The review resolved all 33 original arXiv identifiers and checked metadata, abstracts and selected passages. Paper identity does not establish publication status, code license or reproducibility on the target laptop. The studies below motivate trials. No study certifies this implementation.

## 1. Interaction and voice

The local hypothesis combines a concurrent observer, one fast constrained proposal and a slower recovery path on the same model. Keep microphone interruption independent of model generation. Never release a streamed command prefix. Test whether the original action stops and the revised goal succeeds.

| Paper and version | Scope and engineering interpretation |
|---|---|
| [MiniSkydive: Exploring Open-Source Full-Duplex Agents for Real-Time Computer Use and Interaction · 2612.35593v1](https://arxiv.org/abs/2612.35593v1) | The architecture supports concurrent observation, fast actions and slower reasoning. Its principal model and evaluation setup differ from local Q4. The 47.5% OSWorld-Verified result, 453 Arena points and 865 ms OmniInteract latency are distinct endpoints. Measure the complete local loop. |
| [DuplexCUA-Bench: Benchmarking Full-Duplex Voice Agents for Computer Use · 2612.32416v2](https://arxiv.org/abs/2612.32416v2) | 462 of 589 selected English tasks passed. The main evaluation contained 695 English tasks. Side-talk results of 1/20 and 10/19 concern previously successful tasks and different systems. Keep denominators and exclusions. |
| [Skydive-Neo: An Open-Source Native Full-Duplex Voice Computer-Use Agent · 2612.36607v1](https://arxiv.org/abs/2612.36607v1) | The synthesized speech test uses a 27B backbone and the 470 ms figure uses two-way tensor parallelism. It cannot size a single laptop or establish actual microphone error on names. |
| [DuplexGUI: Benchmarking Full-Duplex Interaction for GUI Agents · 2612.26760v2](https://arxiv.org/abs/2612.26760v2) | The low success interval concerns revisions already understood by the frontend. Add a test that the superseded action never executes and the corrected goal is actually completed. |

## 2. Mobile inference, native actions and grounding

Measure image encoding, text prefill, decode and execution separately. Prefer a semantic adapter when its effect is well specified and authorized. Test hybrid routing against a pure GUI baseline on the same task. A saved step may still require a costly verification pass.

| Paper and version | Scope and engineering interpretation |
|---|---|
| [BlinkAgent: Rethinking On-Device VLM Inference for Low-Latency Mobile GUI Agents · 2612.26032v1](https://arxiv.org/abs/2612.26032v1) | 2.05 seconds measures inference per step on a Galaxy S26 Ultra with a specialized architecture. The improvement is 10.7 percentage points. Sweep image size and output length on target hardware independently. |
| [FireAnt: Frugal Inference and Resource-Efficient Agent for On-device Phone Control · 2612.06285v2](https://arxiv.org/abs/2612.06285v2) | Structured APIs and a portable action layer were trained with mocked applications. A general third-party APK cannot assume equivalent callable APIs. Require a per-app capability probe. |
| [MobiCLI: Benchmarking CLI and Hybrid GUI-CLI Interaction for Mobile Agents · 2612.37049v1](https://arxiv.org/abs/2612.37049v1) | 122 tasks across 18 apps. The best model reached 55.7% and the reported gain was up to 16.4 points. Evaluate a closed set of native operations and keep shell access out of scope. |
| [OS-Native Agents: Autonomous Task Management in the Dynamic Mobile World · 2612.29976v1](https://arxiv.org/abs/2612.29976v1) | 78.4% versus 47.0% used GPT-5.4 against MobileClaw. The 51.1% reduction concerns model calls. Benchmark completion, data exposure and end-to-end time separately. |
| [ExecDroid: A State-Aware Compilation and Execution Framework for Efficient Mobile Automation · 2612.36465v1](https://arxiv.org/abs/2612.36465v1) | The speedup compares reuse with ReAct-based DroidRun on AndroidWorld. The 2B model retrieves and instantiates programs. No universal 200 ms workflow latency follows. Measure guard and verification costs. |
| [ColorGUI Technical Report: A Robust Real-Device Mobile GUI Agent Built on Model-Harness Co-Evolution · 2612.18323v1](https://arxiv.org/abs/2612.18323v1) | The 4.85-point SOP result concerns a separate failure-selected set of 206 tasks. The compression result is relative to synchronous execution. Test the cost of a busy single slot. |
| [Reframing GUI Grounding as Intent-Level Object Detection · 2612.32063v1](https://arxiv.org/abs/2612.32063v1) | The 10.6-point gain compares a trained detector with coordinate prediction. Set-of-Mark numbering is a different intervention. Compare text IDs, overlaid labels and crops on the same controls. |
| [Screenshots Are Not State: Transactional Verification and Compilation for GUI Agents · 2611.39728v3](https://arxiv.org/abs/2611.39728v3) | Late effects complicate retry decisions. The paper uses a fenced work lease and reconciliation. A wait timer alone lacks equivalent evidence. Require verified outcomes and avoid reissuing uncertain actions. |

## 3. Safety and context

Keep actual grants and completed operations outside model history. Preserve useful context without allowing screen or tool content to confer authority. Separate the cost of the rule evaluator from observation, retrieval and consent.

| Paper and version | Scope and engineering interpretation |
|---|---|
| [The Cost of Forgetting: Joint Execution and Context Optimization for Secure Computer-Using Agents · 2612.32538v1](https://arxiv.org/abs/2612.32538v1) | Keeping three screenshots dropped one model’s authorized completions from 24 to 8 while another retained 24 with 120 extra calls. Ledger trials had incomplete token accounting. Measure both utility and denial rate. |
| [MobileGrail: Learning Compact Guardrails for On-Device deployable Mobile GUI Agent Safety · 2611.29847v1](https://arxiv.org/abs/2611.29847v1) | Premature intervention fell to 5.2%, but interception was 76.2% on MobileVeto and median on-device guard latency was 4.7 s. This is a learned guard. An application ledger needs its own evaluation. |
| [NebulaGuard: A Unified Content-Safety and Action-Risk Guardrail for Mobile GUI Agents · 2612.27884v2](https://arxiv.org/abs/2612.27884v2) | Separate instruction safety and action risk. Reported service overhead of 874 ms is relevant to a subsecond target. Do not equate F1 with the probability of a safe session. |
| [Vigil: Automating Symbolic Verification for Mobile GUI Agents · 2612.08860v1](https://arxiv.org/abs/2612.08860v1) | 3.3 ms is a symbolic action check. It excludes the cost of obtaining complete trustworthy predicates in this application. Measure full observation-to-decision latency and rule coverage. |
| [Conartist: Adaptive Agentic Red-Teaming of Computer-Using Agents against Multi-Step Prompt Injection · 2611.29977v1](https://arxiv.org/abs/2611.29977v1) | The reported 66.67% is from the Reddit GUI benchmark and 32.12% from a 576-instance tool benchmark. Use these results to motivate independent controls. |

## 4. Additional security evidence

See [05](./05-safety-and-security.md) for the proposed controls. Match each threat to a testable interface. A deployment-specific failure can justify a test on another platform without predicting its frequency there.

| Paper and version | Scope and engineering interpretation |
|---|---|
| [Authorizing Agent Tool Calls on Clean Model State · 2612.15274v1](https://arxiv.org/abs/2612.15274v1) | Escrow attributes token sources at the serving boundary and evaluates targets using a fork of clean model state. AutoControl proposes deterministic application-side extraction. Name the adaptation explicitly and test it independently. |
| [Securing Agentic AI with OS-Level Intent-Driven Capabilities · 2612.38895v1](https://arxiv.org/abs/2612.38895v1) | The authors call this a vision paper. Intent-derived capabilities are a proposed abstraction. They do not establish that matching app names provides OS-enforced confinement. |
| [BadPhoneAgent: Benchmarking and Jailbreaking Phone-Use Agents for Social Media Misuse · 2612.34327v1](https://arxiv.org/abs/2612.34327v1) | A mobile social-app evaluation supplies the reported rates under its test conditions. Carry over the distinction between observed content and underlying state. Do not use those rates as Windows measurements. |
| [M(IS)USE: Measuring Unrequested Data Access and Actions by Proactive AI Assistants · 2612.33818v1](https://arxiv.org/abs/2612.33818v1) | One replay returned eleven message bodies for one match. Attribute this example here, separate from the HPC session percentages. Audit what was read, what was emitted, and when. |
| [Filesystems for AI Agents: A Survey of Architectural Patterns and Open Design Questions · 2612.31379v1](https://arxiv.org/abs/2612.31379v1) | A survey motivates separating the working copy, commit authority and conflict handling. It does not certify a particular desktop deletion or rollback mechanism. |
| [Defeating Prompt Injections by Design · 2503.18813v2](https://arxiv.org/abs/2503.18813v2) | CaMeL separates control and data and enforces data-flow policies under specified assumptions. Prompt delimiters and a taint bit alone cannot inherit that result. Define exactly which fields may flow to each destination. |
| [Be Careful What LLM Agents Automate in HPC Scientific Workflows · 2612.21307v1](https://arxiv.org/abs/2612.21307v1) | The 67.6% and 76.7% rates concern two coding agents in 103 scientific workflow scenarios. Those are not general assistant error rates. Keep this separate from the M(IS)USE message example. |
| [Skill-Inject: Measuring Agent Vulnerability to Skill File Attacks · 2602.20156v3](https://arxiv.org/abs/2602.20156v3) | Skill-file trust research motivates treating imported instructions as untrusted. It does not measure local screenshot theft. Cite directly only where externally supplied extensions or macros enter scope. |
| [Akvan: An AI Worm with no Off Switch - and No Clear Way to Find One · 2612.24445v2](https://arxiv.org/abs/2612.24445v2) | This is listed in the security bibliography. It provides no direct sizing or acceptance threshold for the proposed release. Retain as further reading or connect to an explicit containment requirement. |
| [Agentic Sandboxes in the Wild: Workloads, Resource Use, and Failures · 2612.38219v1](https://arxiv.org/abs/2612.38219v1) | The setting is a multi-cluster sandbox service. Use it for lifecycle and isolation questions. Per-desktop memory or job-object guarantees require local data. |

## 5. Failure analysis and recovery

Use [09](./09-competitive-landscape-and-real-world-failures.md) to translate these studies into regression cases. Compare clean starts to recovery from previously committed changes.

| Paper and version | Scope and engineering interpretation |
|---|---|
| [Understanding Tool-Mediated Interaction Failures in Agentic GUI Software: An Empirical Study · 2610.31698v1](https://arxiv.org/abs/2610.31698v1) | 335 confirmed failures, 40 applications and 11 patterns. Incorrectness affected 86.6% of failures. The 119 wrong outcomes without a fail-stop signal are a subset. Rank regressions by impact as well as prevalence. |
| [Visual Authority Drift: How GUI Choice Architecture Induces Authorization Failures in Agents · 2611.38080v1](https://arxiv.org/abs/2611.38080v1) | The 12–40% figure is least-privilege correctness in overreach-oriented conditions. High task success can conceal excessive authorization. Score both and record all grants. |
| [What Makes a Wrong Click? An Empirical Analysis of Decision Reliability and Failure Detection in GUI Agents · 2612.06972v1](https://arxiv.org/abs/2612.06972v1) | The strongest fusion uses reasoning entropy, structure-aware coordinates and hidden states. Macro AUROC up to 0.7353 does not give a 10% selective miss guarantee. Run an ablation with actual available logits. |
| [GUITAR: Structured Failure Diagnosis of GUI Agents via State Transitions · 2609.34113v3](https://arxiv.org/abs/2609.34113v3) | 60.4% of failures in 20% of states is conditional on the studied agents and six tasks. Start with modals and changing forms, then derive the local distribution from labeled traces. |
| [AndroidFlux: Evaluating and Reward Modeling Failure Recovery Capabilities in Mobile Use Multimodal Agents · 2610.34384v1](https://arxiv.org/abs/2610.34384v1) | Clean-start ability only partly predicts recovery. Add paired checkpoints before and after recoverable errors and evaluate state restoration, residual effects and eventual success. |
| [Latent Failure, Distant Repair: Benchmarking and Data Synthesis for Error Recovery of Computer-Use Agents in Long-Horizon Cross-Application Workflows · 2610.27645v2](https://arxiv.org/abs/2610.27645v2) | Errors can require repair after context eviction. Test delayed detection beyond the eight-to-ten-turn history rebuild. Preserve action receipts and constraints across compaction. |

## 6. Implementation references to evaluate

| Project family | Idea to evaluate | Evidence required before adopting it |
|---|---|---|
| MiniSkydive | Concurrent perception, fast proposal and conditional deliberation | Complete-response latency and interruption with one local model slot |
| localdive | Local speech recognition and compact visual input | Recovery accuracy, memory and endpoint routing on Windows |
| open-skydive | Interchangeable model and recognition adapters | Shared protocol conformance, stable output parsing and supported deployment |
| DroidRun and AutoGLM | Mobile observation and execution feedback | Device-local permissions, privacy and confirmation without assuming developer tooling |

These project names are research leads. Inspect a pinned version, dependencies and license before reuse. The [arXiv API terms](https://info.arxiv.org/help/api/index.html) cover metadata access. Additional methods referenced in [08](./08-bottleneck-solutions.md) and [10](./10-methodology-intuitive-scientific-engineering.md) are outside the original 33-paper count.

## 7. Which hypotheses the laptop probes can test

Read the [local measurements](./12-slice0-hardware-feasibility-results.md) alongside the papers, keeping their denominators separate.

| Research question | Evidence on this laptop | Next comparison |
|---|---|---|
| Can conditional perception reduce latency? | Dense OCR alone exceeded 175 ms. A warm visual prefill took 675.2 ms. | Compare approved semantic, OCR and image paths on the same labeled scenes under H1. |
| Does reuse preserve decisions? | One 144-token hit matched the cold greedy output. | H2 needs multiple turns and altered images, measured under identical permissions. |
| Does a crop improve small-target accuracy? | One 384 px crop was scored a hit at 11.4 px error. No paired uncropped result was supplied. | Test H3 on independently labeled small controls and report abstentions. |
| Can local voice interrupt work? | Short command recognition was timed after speech collection. | Evaluate interruption from keyword onset and end through blocked dispatch while inference is active. |

[Evaluation definitions](./10-methodology-intuitive-scientific-engineering.md) govern each comparison. None of these probes estimates a published system’s performance.
