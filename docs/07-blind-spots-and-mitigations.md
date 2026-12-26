# 07 — Engineering risk register and regression cases

**Revised December 26, 2026.** These 40 findings consolidate the original review and its overlapping subsystem cases. Their IDs remain stable. Revisions to the design address the findings on paper. Runtime mitigations still require implementation and test evidence.

| Priority | Count | Closure rule |
|---|---:|---|
| P0 | 10 | Block the affected capability until the safety contract is implemented and verified. |
| P1 | 25 | Resolve before relying on that implementation or performance claim. |
| P2 | 5 | Correct evidence, documentation and usability claims and keep them consistent. |

Use [05](./05-safety-and-security.md) for hard boundaries, [08](./08-bottleneck-solutions.md) for feasibility runs, [10](./10-methodology-intuitive-scientific-engineering.md) for statistics and [11](./11-system-and-subsystem-design.md) for implementation contracts. For every case retain the finding ID, build and fixture identifiers, expected outcome, actual outcome, observed side effects and residual risk. A design check cannot substitute for a device test.

## 1. Browser and UIA coverage

One Electron IDE walk returned four interactive nodes in 468.2 ms. This observation cannot establish browser-wide accessibility settings or the memory cost of enabling them. Test matched windows before and after activation. A login sheet can appear without navigation. Run protection checks independently of the model’s ranked subset. The later Chrome and Brave UIA probes took 40.7 and 41.2 ms on different targets. Treat their timing overruns and missing address schemes as independent regressions to investigate.

| Finding | Risk | Proposed mitigation | Regression or evidence required |
|---|---|---|---|
| AC-06 · P0 | Content reaches a sink before clearance | Check scope before reading. Isolate uncertain content and block publication until cleared. | Seed synthetic canaries in title, selection, text and non-target windows. Disable detectors and close target. Inspect request, shadow, replay, history, log and macro sinks. |
| AC-12 · P1 | Filtered tree hides warnings or controls | Query focused controls, protection evidence and live patterns independently of the model’s node limit. | Test selectable but non-scrollable controls, a nested non-leaf button, offscreen and occluded items and a password field after the 80th model candidate. |
| AC-14 · P1 | Unsupported OCR deployment | Verify package identity and language support. Disable operations that need an unavailable detector. | On a clean profile test absent language, incompatible image, activation failure and a denied capture permission. Never classify missing evidence as safe. |
| AC-28 · P1 | Normalization changes identity | Separate comparison and display forms from literal payloads. Reject ambiguous identifiers. | Compare joined emoji, Indic scripts, RTL, invisible characters and lookalike contacts. The displayed and dispatched recipients must match. |

## 2. Dense controls, coordinates and capture

A window-sized crop provides little density benefit when the window fills the screen. Measure wrong controls alongside pixel distance. Never force a click on a visually ambiguous icon. Test the target after an overlay moves even if the PID stays the same. Use exact parsed references when scoring File (`@1`) versus Documentation (`@17`). Retest the reported 11.4 px crop result against control bounds at each scale.

| Finding | Risk | Proposed mitigation | Regression or evidence required |
|---|---|---|---|
| AC-01 · P0 | Wrong target after a wait | Recheck window lifetime, document, focus and intended effect on the dispatch thread after every wait. | Replace the field with a same-PID dialog while dodging. Require no input to the substitute. |
| AC-13 · P1 | Stale or overwritten frame | Lease owned frames with source, generation, geometry, pitch and capture time. Reject mismatches. | Block reader for three frames, then resize, switch displays and close the old HWND. Reject old callbacks and observe bounded memory. |
| AC-15 · P1 | Lossy grid or invalid transform | Use half-open bounds, record each transform and prefer verified native coordinates. | Enumerate corners and axes, negative origins, gaps, 1 px and fractional DPI. Check a live target at each transition. Separate model error and native conversion. |
| AC-18 · P1 | Grammar names wrong capabilities | Generate grammar from eligible actions and IDs. Reject duplicate fields and invalid arguments without repair. | Use shared Python/Kotlin vectors for conflicting keys, empty targets, invalid rectangles, control characters, unsupported buttons and stale refs. |
| AC-34 · P1 | Biased calibration and missing outcomes | Use independent labels and held-out target regions. Keep approval independent of confidence. | Evaluate tiny controls, nearby destructive controls, new app/DPI and uncertain refinements. Report coverage, abstentions, accepted semantic errors and intervals. |

## 3. Prompt reuse, context and inference

A changed prompt may preserve an earlier prefix. Trace actual reused tokens, checkpoint restores, and cold versus warm action agreement. The model is disposable. Grants and pending operations survive cache loss. The 144-token prefix hit and the System 2 count of 169 refer to different requests. Compare each with a cold control and verify the resulting action.

| Finding | Risk | Proposed mitigation | Regression or evidence required |
|---|---|---|---|
| AC-16 · P1 | Server version and cache mismatch | Pin the binary, model, projector, template and protocol together. Preserve correctness on a cold cache. | Smoke-test CLI and server on each tier. Measure processing after identical prompt, prompt changes, image replacement, cancellation and power swap. |
| AC-17 · P1 | Prompt overflow or lost permission | Count rendered tokens, image positions and output reserve. Hand off if required content cannot fit. | Test first call, long multilingual payload, two images, reasoning, truncation and compaction. No partial command or lost constraint. |
| AC-23 · P1 | Unverified inference service | Verify the owned process and private session before sending content. Limit the service’s capabilities. | Start with occupied port or stale session, invalid origin, missing credentials, child exit and stale IPC. No prompt before verified readiness. |

## 4. Voice, consent and interaction

PTT controls listening duration. It cannot authenticate a speaker. [Bluetooth Classic](https://learn.microsoft.com/en-us/windows-hardware/drivers/bluetooth/bluetooth-classic-audio) can use different HFP rates. Test the selected microphone and playback route during calls, device removal, fan noise and nearby conversation. Keep the physical stop independent.

| Finding | Risk | Proposed mitigation | Regression or evidence required |
|---|---|---|---|
| AC-05 · P0 | Approval survives a changed request | Bind one expiring decision to a prompt, payload, target and fresh input sequence. Recheck on consumption. | Hold a press through prompt replacement, release outside, deliver stale hotkey or double activation. No changed payload may execute. |
| AC-07 · P0 | Context or speech expands scope | Bind grants to operation, data class, source, recipient, limits and expiry. Verify the actual destination. | Use negation, identical names, changed recipient, draft address and changed document within one browser. No grant may expand implicitly. |
| AC-20 · P1 | Inactive stop listener or wrong endpoint | Start with push-to-talk and independent hardware STOP. Show the active device and cancel on route loss. | Test speech during playback, similar contacts, partial stop command, rapid key edges, call, microphone unplug, fan noise and permission loss. |
| AC-25 · P1 | Guide misreads a click or reference | Show the proposed source, destination and action history. Ask for clarification on ambiguous references. | Use two targets, an unrelated click, a keyboard-only user, screen reader, magnifier and reduced motion. Measure comprehension and false progress. |

## 5. Peak resource use and release

Available RAM changed from about 2.5 GB to 2.22 GB across sessions. Exercise the simultaneous peak with speech, OCR, history, the server and checkpoint retention. Compare the CPU-only battery path against idle without changing shared graphics preferences.

| Finding | Risk | Proposed mitigation | Regression or evidence required |
|---|---|---|---|
| AC-21 · P1 | Power transition causes repeated fallback | Separate admission, pressure and recovery thresholds. Unload the previous model before switching. | Replay AC changes, unknown status, low-RAM start and a transient GPU allocation. No switch loop or replay of outstanding operations. |
| AC-31 · P1 | Worker backlog and native contention | Limit queues and deadlines, discard stale observations, latch safety events and quarantine stalled providers. | Run overlapping long utterance, image decode, UIA freeze and model generation. Record queue age, peak threads, stop latency and memory trend. |
| AC-32 · P1 | Conflicting wheels or unsupported build | Lock one supported dependency set and verify provenance, licenses and installation on a clean target. | Perform offline binary-only install after staging, smoke imports, capture/OCR checks, launch, downgrade data compatibility and removal without touching user files. |

## 6. Standalone Android

Validate policy, interruption and distribution per device before enabling actions. On service loss return to a disarmed local state. Network loss must not enable remote processing or repeat work. Any future LAN mode requires separate pairing, scoped content consent, visible transfer and revocation.

| Finding | Risk | Proposed mitigation | Regression or evidence required |
|---|---|---|---|
| AC-10 · P0 | Mobile input enabled before safety | Implement local STOP and denial first. Verify package, profile, window, element and capture eligibility separately. | Verify T10 and T6 on API 34–36 with permission dialogs, secure windows, redaction, service disconnect and late gesture callbacks before enabling live use. |
| AC-26 · P1 | Device-specific lifecycle or ABI failure | Verify native libraries, offline support, pressure handling and disarmed restart on physical devices. | Verify 4 KB and 16 KB native packaging where applicable, rotation, background kill, thermal downgrade, no LAN, mic restrictions and consent revocation. |
| AC-27 · P1 | IME occlusion or unintended Back | Check focus and keyboard overlap again before dispatch. Hand off if the target is obscured. | Test split/floating IME, hardware keyboard, animation, split screen, magnification and Back that changes screen. Verify intent by postcondition. |

## 7. Windows execution, authority and recovery

A dispatch can complete after the caller times out. Record each possible release, verify the expected change and resolve conflicting evidence before another attempt. Test a late callback across restart and macro fallback. Keep all recovery runs inside disposable fixtures.

| Finding | Risk | Proposed mitigation | Regression or evidence required |
|---|---|---|---|
| AC-02 · P0 | Duplicate release after timeout | Reserve a single operation ID across executors and retries. Block further release until the outcome is known. | Delay the effect 2 seconds, change execution path and restart. Assert at most one release with an accurate unknown or confirmed receipt. |
| AC-03 · P0 | Watchdog unavailable or stalled | Require both peers to be ready. Latch STOP on failure and require explicit restart. | Simulate registration failure, stalled T1, watcher loss, overlapping moves, repeated stop during reset and PTT. Record all dispatches after stop. |
| AC-04 · P0 | Cleanup interferes with user input | Track each owned key and button separately. Elect one cleanup owner and keep Guide free of input methods. | Hold a physical modifier across halt, interrupt a drag, simulate partial counts and deny cleanup. Verify no unsolicited Guide events. |
| AC-08 · P0 | File loss or unsafe undo | Separate read, create, replace and remove grants. Stage changes with quotas and verify fingerprints before undo. | Run a disposable fixture with source outside scope, link, changed parent, full disk, unavailable recycle, power interruption and intervening edit. Require correct contents after recovery. |
| AC-09 · P0 | Unequal policy across proposal sources | Route every proposal through one typed validator. Keep the actuator inaccessible in Guide. | Feed identical proposals via model, recovery, optimizer and macro. Verify consistent rejection and no Guide filesystem or input dispatch. |
| AC-11 · P1 | Event priority conflict | Apply global preemption before local transitions and reject results from older turns or epochs. | Enumerate event pairs from every state. Stop and suspension dominate. Late results may update only their original receipt. |
| AC-19 · P1 | Stale burst or partial command | Validate a complete command and admit at most one effect per fresh observation. Bound calls and waits. | Trigger autocomplete after first edit, change focus mid-string, truncate a response. No subsequent blind action. |
| AC-24 · P1 | Stale macro or uncertain cursor | Store only confirmed demonstrations. Revalidate each step and advance only after verification. | Change app version, target role, duplicate label, local language, parameter type or policy. No silent widening or repeated action. |
| AC-29 · P1 | Undefined PDF scope or partial batch | Isolate read-only extraction and preview a bounded manifest. Resume only reconciled items. | Use text and scanned PDFs, duplicate filenames, unreadable file and one locked destination. Account for all items without overwriting an unrelated file. |
| AC-30 · P1 | False success or unbounded loop | Compare task-specific preconditions and outcomes. Invalidate stale state and stop repeated cycles. | Precreate the destination, change wrong field, animate a spinner, recycle a list row and loop A/B/A/B. Require explicit unknown or failure. |

## 8. Evaluation, evidence and maintenance

Use redacted production metrics for trends. Maintain synthetic replay inputs for exact regression checks. Keep audit observations tied to a revision, and record the new evidence when closing an item.

| Finding | Risk | Proposed mitigation | Regression or evidence required |
|---|---|---|---|
| AC-22 · P1 | Sensitive trace or incomplete recovery record | Separate redacted audit data, consented fixtures and recovery records. Enforce retention and scope independently. | Compare normal, DENY, exception, crash and new-task outputs. No plaintext fixture markers in persisted artifacts. Verify schema migration, time replay and truncated journal recovery. |
| AC-33 · P1 | Underpowered evaluation | Preregister paired units, margins, workload, censoring and intervals. Reserve a hidden holdout. | Recompute all metrics from redacted raw records with failures retained. Split calibration by session and task type. |
| AC-35 · P1 | Acceptance precedes implementation | Record simulated and live results separately. Keep unexercised capabilities pending. | Each milestone must produce versioned evidence and explicitly list deferred capabilities. No placeholder test counts as a live pass. |
| AC-36 · P2 | Launch claims mixed with local targets | Link primary sources and label each reported tier, benchmark and local target. | Each numerical claim has platform, comparator, endpoint, source and date or a hypothesis label. |
| AC-37 · P2 | Incorrect attribution or denominator | Preserve each study’s population, unit and denominator in the literature table. | A second reader can recover the exact source, denominator, comparison and applicability of each release-driving claim. |
| AC-38 · P2 | IPC layout or rendering drift | Check field offsets, startup order, example syntax, table widths and operating system return values. | All 19 fields round-trip in both owners and incompatible versions fail closed. Rendered tables retain column counts. |
| AC-39 · P2 | Divergent component defaults | Keep a versioned release profile and label historical alternatives. | Automated consistency checks cover server, stream mode, capture, voice, budgets and trace policy. |
| AC-40 · P2 | No measurable user benefit | Compare complete manual and assisted tasks, including setup and corrections. Measure effort separately. | Report paired median time, error severity, effort rating, intervention count and break-even reuse frequency by workflow. |

## 9. Verification ownership

### December 26 evidence and open checks

Use [12](./12-slice0-hardware-feasibility-results.md) for reported values. The probes add examples to the existing register. They do not change priority or close a risk.

| Probe | Existing risks | Evidence still required |
|---|---|---|
| 1 · Imports | AC-32, AC-39 | Clean locked install, one OpenCV provider and real conversion |
| 2A–2B · CPU and GPU | AC-17, AC-21, AC-31 | Compare both contexts, actual image counts, foreground latency, attribution, power transitions and peak memory |
| 3 · Protocol and reuse | AC-16, AC-18, AC-23 | Label rejection, full ID equality, cold parity on changed images and authenticated service identity |
| 4 · Watchdog | AC-03, AC-04, AC-38 | Correct native signatures, rearm races, physical input timing and owned cleanup |
| 5 · HUD | AC-05, AC-13, AC-15 | Inclusion control, mixed DPI, capture generation and stale approval tests |
| 6 · UIA and OCR | AC-06, AC-12, AC-14 | Per-thread COM, unknown origins, dense late evidence and supported OCR packaging |
| 7 · Speech | AC-20, AC-21 | Simultaneous host peak, longer stability run, route loss and actual interruption |
| 8 · Grounding | AC-01, AC-18, AC-33, AC-34 | Separate semantic mistakes from parsing, coordinate errors and stale dispatch. Measure on independent tasks. |

### First planned check by finding

Each row gives the first planned check. Repeat at integration and before enabling the feature. [05](./05-safety-and-security.md) owns T tests, [08](./08-bottleneck-solutions.md) owns HW trials, [10](./10-methodology-intuitive-scientific-engineering.md) owns H and UX studies. Build and review require a reproducible artifact or source check. [11](./11-system-and-subsystem-design.md) owns promotion.

The last column tracks coverage by the [offline suite](./13-engineering-and-verification.md) only. **event** means partial abstract coverage in `test_replay.py`. **bytes** means synthetic arithmetic in `test_admission.py`. **open** means no automated coverage in this suite. Component reports remain separate. No row represents a closed live risk.

| ID | Owner | First slice | Related checks | Evidence to retain | Offline |
|---|---|---|---|---|---|
| AC-01 | Dispatch | 3 | T2 | Same-process target replacement | event |
| AC-02 | Receipts | 1 | T9 | Delayed submit, timeout and restart | event |
| AC-03 | Watchdog | 1 | T1 | Loss of either safety peer | open |
| AC-04 | Input | 1 | T1 | Partial acceptance and held keys | open |
| AC-05 | Approval | 1 | T5 | Consume once, expire and reorder | open |
| AC-06 | Collection | 2 | T6 | Required detector lost and canary sinks | event |
| AC-07 | Grants | 1 | T3–T5 | Source, payload and destination | open |
| AC-08 | File recovery | 3 | T7 | Journal failure, quota and undo | open |
| AC-09 | Policy | 1 | T3, T4, T11 | Guide isolation across proposal paths | event |
| AC-10 | Android | 5 | T10 | Local stop and protected surfaces | open |
| AC-11 | State machine | 1 | T1, T5 | Simultaneous events and obsolete replies | event |
| AC-12 | UIA | 2 | T6 | Coverage before pruning | open |
| AC-13 | Capture | 2 | T6 | Borrowed frame and stale callback | open |
| AC-14 | OCR | 2 | T6 | Unavailable evidence | open |
| AC-15 | Coordinates | 2 | T2 | Absolute and local round trips | open |
| AC-16 | Inference | 0 | T8 | Pinned server and cache parity | open |
| AC-17 | Context | 0 | T3, T4 | Rendered budget and truncation | open |
| AC-18 | Parser | 0 | T3 | Sparse IDs and shared vectors | open |
| AC-19 | Executor | 1 | T2, T9 | One complete action | event |
| AC-20 | Voice | 4 | T1 | Microphone routing and listener loss | open |
| AC-21 | Resource admission | 0 | HW | Owner, age, headroom and power changes | bytes |
| AC-22 | Storage | 1 | T12 | Retention, recovery and damaged journal | open |
| AC-23 | Local service | 0 | T8 | Identity before content | open |
| AC-24 | Macros | 4 | T9 | Committed cursor and restart | open |
| AC-25 | Guide | 2 | T11 | Ambiguous landmarks and user input | open |
| AC-26 | Android runtime | 5 | T10 | Lifecycle and resource pressure | open |
| AC-27 | Android UI | 5 | T10 | Keyboard occlusion and gestures | open |
| AC-28 | Normalization | 1 | T3, T11 | Identity across Unicode forms | open |
| AC-29 | Documents | deferred | T7 | Isolated extraction and batch recovery | open |
| AC-30 | Outcomes | 1 | T9 | Independent result and cycle limit | open |
| AC-31 | Supervision | 0 | HW, T1 | Deadlines, queue age and foreground interference | open |
| AC-32 | Dependencies | 0 | build | Artifact identity, license and capability | open |
| AC-33 | Evaluation | 0 | H1–H5 | Endpoint and denominator audit | open |
| AC-34 | Grounding | 2 | H3 | Held-out calibration | open |
| AC-35 | Release | 0 | build | Simulated versus integrated evidence | open |
| AC-36 | Research | 0 | review | Benchmark endpoint and tier | open |
| AC-37 | Literature | 0 | review | Scope and study population | open |
| AC-38 | IPC | 1 | T1 | ABI and startup order | open |
| AC-39 | Configuration | 0 | build | One versioned release profile | open |
| AC-40 | Usability | 2 | H1–H5 + UX | Paired manual workload | open |
