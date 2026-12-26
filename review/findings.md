# Engineering register · 40 decisions and acceptance tests

[Review](./README.md) · [CSV for sorting and tracking](./findings.csv) · [Paper audit](./papers.md)

P0 blocks the affected live capability. P1 is required for a reliable supported release. P2 resolves evidence, maintenance or measurement debt. The component labels identify suggested owners. Each test is proposed and has not been passed by a live AutoControl build. References identify the exact snapshot using document number and line. Related sources support the underlying behavior or design rationale. Severity and proposed gates are engineering judgments.

## Critical boundaries

### AC-01 · P0 · Executor

Process checks accept a same-process modal or new tab. An awaited overlay move opens a second stale interval.

05 L131–136,217 · 09 L36 · 11 L448–458 · [Supporting reference](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-windowfrompoint)

- **Decision.** Bind the target to one document, window lifetime, generation, focus and effect. Renew the guard after waits and on the dispatching thread.
- **Acceptance test.** Replace the field with a same-PID dialog while dodging. Allow no input to the substitute or subsequent burst.

### AC-02 · P0 · Executor

Successful work can be resubmitted after an early return, timeout or failed macro postcondition. A two-stall threshold already permits two releases.

05 L152–154,224 · 09 L32 · 10 L147,161 · 11 L455,504 · [Supporting reference](https://arxiv.org/abs/2611.39728v3)

- **Decision.** Reserve one logical operation before dispatch across every executor and retry source. Fence uncertain outcomes until reconciled.
- **Acceptance test.** Delay the effect 2 seconds, change execution path and restart. Assert at most one release with an accurate unknown or confirmed receipt.

### AC-03 · P0 · Watchdog

The watchdog lacks a reciprocal health guarantee. Suppression, blocked callbacks and an unacknowledged stop can outlast the latency target.

05 L67,73–80 · 07 L85–86 · 08 L149–153 · 11 L253–275,600,614 · [Supporting reference](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-registerhotkey)

- **Decision.** Require fresh readiness before every effect, latch on death and handle repeated stops by acknowledged sequence. Disallow silent rearm.
- **Acceptance test.** Simulate registration failure, stalled T1, watcher loss, overlapping moves, repeated stop during reset and PTT. Record all dispatches after stop.

### AC-04 · P0 · Input

Releasing every modifier can interfere with user-held keys or inject during Guide. Mouse downs and partial input counts are unaccounted for.

04 L31–36 · 05 L78 · 07 L86 · 11 L111,272,458,614 · [Supporting reference](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)

- **Decision.** Track driver-owned press state by left/right key and button. Bound grouped input. Report unknown recovery and keep Guide incapable of injection.
- **Acceptance test.** Hold a physical modifier across halt, interrupt a drag, simulate partial counts and deny cleanup. Verify no unsolicited Guide events.

### AC-05 · P0 · Approvals

Timestamp correlation is reusable across changed prompts and does not bind the exact operation. Hotkey and mouse branches differ.

05 L65,169 · 10 L139 · 11 L122–125,254–260,473–475 · [Supporting reference](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getmessageextrainfo)

- **Decision.** One immutable prompt, arguments, target, fresh sequence baseline, expiry, consumed flag and full revalidation for both branches. Separate resume from approval.
- **Acceptance test.** Hold a press through prompt replacement, release outside, deliver stale hotkey or double activation. No changed payload may execute.

### AC-06 · P0 · Privacy

Frame capture and selected text can precede protection checks. Missing detectors and monitor fallback broaden the exposure. Wiping JPEG alone misses other copies.

04 L40,70 · 05 L138–140,199–200 · 10 L208 · 11 L206–210,308–317,424,481,609–612 · [Supporting reference](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowdisplayaffinity)

- **Decision.** Precheck scope before collection. Block known protected targets. Keep uncertain content out of every publication sink. Require explicit permission before widening capture.
- **Acceptance test.** Seed synthetic canaries in title, selection, text and non-target windows. Disable detectors and close target. Inspect request, shadow, replay, history, log and macro sinks.

### AC-07 · P0 · Policy

Foreground app, inferred path, domain or voice transcription can be mistaken for user authority. An allowed endpoint can receive unapproved data.

05 L89–126,151 · 06 L24–25 · 11 L311,346–350,418–441 · [Supporting reference](https://arxiv.org/abs/2612.15274v1)

- **Decision.** Require explicit operation, target, data class, recipient, limits and expiry. Treat selection as data. Check the actual committed destination or hand off.
- **Acceptance test.** Use negation, identical names, changed recipient, draft address and changed document within one browser. No inferred authority may expand.

### AC-08 · P0 · Files

Only destination write scope is clear. Listing, source reads, move removal, link traversal, privacy of backups and crash recovery lack independent bounds.

05 L141–146,178–182 · 10 L162 · 11 L400–404,421,434,461 · [Supporting reference](https://learn.microsoft.com/en-us/windows/win32/fileio/hard-links-and-junctions)

- **Decision.** Separate read, create, replace and remove grants. Bind stable identities. Use bounded durable staging, original and post-write fingerprints, quotas and conflict-safe undo.
- **Acceptance test.** Run a disposable fixture with source outside scope, link, changed parent, full disk, unavailable recycle, power interruption and intervening edit. Require correct contents after recovery.

### AC-09 · P0 · Policy

Guide treats list as pure while its grammar omits files. Recovery can bypass grammar. A generic key, swipe or edit can have a committing consequence.

05 L148–154 · 09 L39,42,49 · 11 L150–155,350,358–362,431–441 · [Supporting reference](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/)

- **Decision.** Enforce one typed allowlist after every source. Give Guide only observation and presentation methods. Any uncertain effect requires manual handoff.
- **Acceptance test.** Feed identical proposals via model, recovery, optimizer and macro. Verify consistent rejection and no Guide filesystem or input dispatch.

### AC-10 · P0 · Mobile safety

The Android roadmap adds live execution before porting the policy. A successful display screenshot does not establish a safe window or safe accessibility text.

04 L60–72 · 05 L139–140,225 · 06 L145–148 · 11 L511–513 · [Supporting reference](https://support.google.com/googleplay/android-developer/answer/10964491?hl=en)

- **Decision.** Implement the deny and stop paths first. Gate package, user/profile, window, element and capture eligibility independently. Separate store eligibility from API feasibility.
- **Acceptance test.** Verify T10 and T6 on API 34–36 with permission dialogs, secure windows, redaction, service disconnect and late gesture callbacks before enabling live use.

## Correctness and reliability

### AC-11 · P1 · State machine

Halt, suspension, PTT and stale result precedence diverge. Diagram omits several active-state transitions and the enum lacks game suspension.

06 L20 · 10 L122–154,160 · 11 L105–110,128,157–169,481,616 · [Supporting reference](https://learn.microsoft.com/en-us/windows/win32/api/synchapi/nf-synchapi-setevent)

- **Decision.** Define global preemption and entry/exit rules independent of the diagram. Include disarmed and manual states. Stamp all work with task, turn, observation and epochs.
- **Acceptance test.** Enumerate event pairs from every state. Stop and suspension dominate. No late completion can publish or act.

### AC-12 · P1 · UIA

Wrong scroll property, inconsistent cache sets and pruning can suppress critical evidence. OCR text and geometric centers need not be actionable.

04 L22–27 · 07 L10–14 · 08 L28–36 · 11 L302–312 · [Supporting reference](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-control-pattern-availability-propids)

- **Decision.** Use SDK constants, query focus and safety evidence independently of the model cap, prefer verified patterns and validate live target semantics.
- **Acceptance test.** Test selectable but non-scrollable controls, a nested non-leaf button, offscreen and occluded items and a password field after the 80th model candidate.

### AC-13 · P1 · Capture

Window visibility, secondary popup clipping, border behavior and zero-copy assumptions diverge. A stale frame can survive a target switch.

04 L13–20 · 08 L37–38 · 11 L49,316–322,612 · [Supporting reference](https://learn.microsoft.com/en-us/uwp/api/windows.graphics.capture.graphicscapturesession.includesecondarywindows?view=winrt-26100)

- **Decision.** Lease frames by capture generation, source, geometry, pitch and time. Fail closed on mismatch. Use bounded latest-frame storage for perceptual work.
- **Acceptance test.** Block reader for three frames, then resize, switch displays and close the old HWND. Reject old callbacks and observe bounded memory.

### AC-14 · P1 · Deployment

Unpackaged OCR support, locale, display permissions and empty recognizer lists affect both perception and safety.

07 L14 · 08 L34–36 · 11 L320–322,584,611 · [Supporting reference](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr?view=winrt-26100)

- **Decision.** Choose supported package identity or bounded alternative. Restrict live capabilities when prerequisite detectors are unavailable.
- **Acceptance test.** On a clean profile test absent language, incompatible image, activation failure and a denied capture permission. Never classify missing evidence as safe.

### AC-15 · P1 · Geometry

Integer model space is lossy. A one-pixel crop can map outside. Letterboxing, OCR downscale, split displays and Qt islands require distinct inverses.

03 L16 · 04 L29–33 · 08 L50–56 · 11 L285–299,321,598 · [Supporting reference](https://doc.qt.io/qt-6/highdpi.html)

- **Decision.** Define half-open rectangles, reject empty sizes and record all transforms per frame. Use native coordinates for verified elements.
- **Acceptance test.** Enumerate corners and axes, negative origins, gaps, 1 px and fractional DPI. Check a live target at each transition. Separate model error and native conversion.

### AC-16 · P1 · Model service

Model/provider, flags, stream support and cache claims are version dependent. One slot may serialize shadow, recovery and foreground work.

03 L51–52 · 08 L64–96 · 11 L331–352,412 · [Supporting reference](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)

- **Decision.** Pin release, projector, template, binary and protocol. Cancel stale work. Prioritize user work. Never require a complete cache hit for correctness.
- **Acceptance test.** Smoke-test CLI and server on each tier. Measure processing after identical prompt, prompt changes, image replacement, cancellation and power swap.

### AC-17 · P1 · Context

Half of UTF-8 bytes is no guaranteed token bound. Recall adds an image and new history, and templates can alter the prefix.

04 L19 · 07 L32–42 · 09 L35 · 11 L347–352,496 · [Supporting reference](https://huggingface.co/Qwen/Qwen3.5-4B/raw/main/config.json)

- **Decision.** Compute actual rendered prompt cost, media positions and output reserve for each branch. Bound untrusted input. Fail safely if immutable items alone exceed context.
- **Acceptance test.** Test first call, long multilingual payload, two images, reasoning, truncation and compaction. No partial command or lost constraint.

### AC-18 · P1 · DSL

Edit IDs, scroll units, JSON keys and platform-specific gestures are ambiguous. Forced crop refinement can change intent. Right clicks can become Invoke.

06 L89–104 · 09 L33,39 · 11 L357–409,454,598

- **Decision.** Single AST contract with action-specific arity, closed keys and IDs, no repeated fields, platform filter and abstention in refinement. Do not silently repair meaning.
- **Acceptance test.** Use shared Python/Kotlin vectors for conflicting keys, empty targets, invalid rectangles, control characters, unsupported buttons and stale refs.

### AC-19 · P1 · Runtime

A burst can cross hover, autocomplete, waits, focus change or partial typing. Output and execution time are unbounded by the claimed 18 tokens.

06 L10–18 · 09 L40 · 10 L81–84 · 11 L357–383,447–458

- **Decision.** Default to one effect per fresh observation. Batch only operations with verified synchronous preconditions. Cap decode, waits, calls and execution separately.
- **Acceptance test.** Trigger autocomplete after first edit, change focus mid-string, truncate a response. No subsequent blind action.

### AC-20 · P1 · Voice

Listening closes before the advertised hands-free stop path. PTT is not speaker authentication. Device names cannot guarantee routing.

03 L61–66 · 05 L79,90 · 07 L49–55 · 08 L121–131 · 10 L228 · 11 L481–486 · [Supporting reference](https://learn.microsoft.com/en-us/windows-hardware/drivers/bluetooth/bluetooth-classic-audio)

- **Decision.** Launch PTT-only with independent stop. Separate opt-in hands-free SLA, explicit route validation, capture indicator and cancellation on device loss.
- **Acceptance test.** Test speech during playback, similar contacts, partial stop command, rapid key edges, call, microphone unplug, fan noise and permission loss.

## Resources, storage and workflows

### AC-21 · P1 · Operations

Comparing post-load free VRAM with a preload threshold can cause endless downgrades. Idle power and spill behavior are device-dependent.

03 L12–18 · 07 L63–68 · 08 L102–114 · 11 L613–615 · [Supporting reference](https://nvidia.custhelp.com/app/answers/detail/a_id/5490)

- **Decision.** Use separate admission, sustained pressure and recovery thresholds. Account for server cache and process memory, avoid overlap on tier swap, prevent flapping.
- **Acceptance test.** Replay AC changes, unknown status, low-RAM start and a transient GPU allocation. No switch loop or replay of outstanding operations.

### AC-22 · P1 · Storage

Default trace flush conditions diverge. Raw input payloads and retained undo data can include sensitive content. A hash-only record cannot replay perception.

05 L196–206 · 08 L171–172 · 10 L167,206–208 · 11 L492–504 · [Supporting reference](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)

- **Decision.** Separate redacted audit records, explicitly consented replay fixtures and undo journal. Define owner, retention, origin, consent, deletion and task-bound recall.
- **Acceptance test.** Compare normal, DENY, exception, crash and new-task outputs. No plaintext canaries. Verify schema migration, time replay and truncated journal recovery.

### AC-23 · P1 · Service boundary

A fixed port, token and child launch do not fully identify the peer. A blanket tool timeout conflicts with a warm service and user-owned app lifetime.

05 L39,176,191–196,223 · 08 L74–95,143 · 11 L248,336–338,460 · [Supporting reference](https://nvd.nist.gov/vuln/detail/CVE-2025-66414)

- **Decision.** Verify child and private session before transmitting content. Limit exposed features. Apply distinct policies to service, tools and launched applications. LAN remains separate.
- **Acceptance test.** Start with occupied port or stale session, invalid origin, missing credentials, child exit and stale IPC. No prompt before verified readiness.

### AC-24 · P1 · Macros

Stored steps need consent, schema compatibility, safe slot substitution and an execution cursor. Replaying an uncertain step risks duplicates.

02 L50–55 · 06 L142 · 10 L161–162 · 11 L501–504 · [Supporting reference](https://arxiv.org/abs/2612.36465v1)

- **Decision.** Record only confirmed demonstrations. Require typed parameters and scope revalidation. Advance cursor after verified effects. Invalidate changed templates.
- **Acceptance test.** Change app version, target role, duplicate label, local language, parameter type or policy. No silent widening or repeated action.

### AC-25 · P1 · Product

A short halo and any subsequent click are weak evidence of comprehension. A single anchor cannot encode two independently pointed locations.

02 L27 · 06 L24–25 · 10 L31–45,197–203 · 11 L15–18,411–412 · [Supporting reference](https://www.microsoft.com/en-us/research/publication/principles-mixed-initiative-user-interfaces/)

- **Decision.** Keep a persistent reviewable action history. Require explicit source and destination, abstain on ambiguity and separate training consent from Guide.
- **Acceptance test.** Use two targets, an unrelated click, a keyboard-only user, screen reader, magnifier and reduced motion. Measure comprehension and false progress.

### AC-26 · P1 · Mobile runtime

Fixed process-kill and thermal thresholds, service availability and energy benefits are unsupported. Native ABI compatibility is unspecified.

03 L23–25 · 04 L50–56,72 · 07 L74–79 · 08 L139–143 · 11 L511–513 · [Supporting reference](https://source.android.com/docs/core/perf/lmkd)

- **Decision.** Profile on real low-memory devices. Define a pressure state, unloading, post-kill restart, compatible native libraries, supported language and offline fallback.
- **Acceptance test.** Verify 4 KB and 16 KB native packaging where applicable, rotation, background kill, thermal downgrade, no LAN, mic restrictions and consent revocation.

### AC-27 · P1 · Mobile input

An IME top edge cannot represent floating or split keyboards. Global Back can navigate away and a gesture can cancel user input.

04 L59–63 · 09 L52–56,74 · 11 L511 · [Supporting reference](https://developer.android.com/reference/android/accessibilityservice/AccessibilityService)

- **Decision.** Track window intersections and focus generations. Prefer supported semantic actions. Hand off on ambiguous occlusion or ongoing user activity.
- **Acceptance test.** Test split/floating IME, hardware keyboard, animation, split screen, magnification and Back that changes screen. Verify intent by postcondition.

### AC-28 · P1 · Privacy and usability

Stripping all zero-width characters changes legitimate script and emoji content. Display text and comparison text serve distinct purposes.

05 L90–95 · 10 L216–217 · 11 L190–192,389–390,435–441

- **Decision.** Use separately escaped display and normalized comparison forms. Preserve authorized literal payloads, reject ambiguous identifiers and restrict model-control delimiters per template.
- **Acceptance test.** Compare joined emoji, Indic scripts, RTL, invisible characters and lookalike contacts. The displayed and dispatched recipients must match.

### AC-29 · P1 · Workflow feasibility

The 30-invoice example lacks a PDF ingestion interface and conflicts with illustrative write and step budgets. Partial batch semantics are undefined.

05 L107–114,182 · 06 L88–102 · 10 L201 · 11 L17,400–404,461

- **Decision.** Define an explicit read-only document extractor, provenance, duplicate handling, preview manifest, batch quotas, interruption and resume. Keep parsing isolated.
- **Acceptance test.** Use text and scanned PDFs, duplicate filenames, unreadable file and one locked destination. Account for all items without overwriting an unrelated file.

### AC-30 · P1 · State verification

A frame hash or file existence cannot distinguish a wrong branch, preexisting output, stale Explorer view or an unrelated animation.

09 L32,37,60 · 10 L75 · 11 L233,455,461 · [Supporting reference](https://osworld-v1.xlang.ai/)

- **Decision.** Define typed goal-specific validators using before/after identities. Invalidate derived state after every tool action and detect longer cycles.
- **Acceptance test.** Precreate the destination, change wrong field, animate a spinner, recycle a list row and loop A/B/A/B. Require explicit unknown or failure.

## Delivery, evaluation and evidence

### AC-31 · P1 · Concurrency

Native inference, OCR and speech pools may oversubscribe CPU. A timed-out caller does not release a hung UIA worker.

06 L33–49 · 08 L30,114 · 11 L72–77,318–322,484,596 · [Supporting reference](https://onnxruntime.ai/docs/performance/tune-performance/threading.html)

- **Decision.** Choose bounded queues and deadlines per workload. Drop stale perception only. Keep safety events lossless or latched. Quarantine a blocked provider.
- **Acceptance test.** Run overlapping long utterance, image decode, UIA freeze and model generation. Record queue age, peak threads, stop latency and memory trend.

### AC-32 · P1 · Release

No lockfile exists. The proposed resolver override selects two distributions sharing cv2. Source-only policy and Nuitka packaging use different build assumptions.

03 L19 · 05 L202–204 · 08 L160 · 11 L26,519–524,583–595 · [Supporting reference](https://docs.astral.sh/uv/reference/settings/#exclude-dependencies)

- **Decision.** Pin one supported dependency path. Separate end-user binary install and release CI. Verify artifacts, licenses and provenance on a clean target.
- **Acceptance test.** Perform offline binary-only install after staging, smoke imports, capture/OCR checks, launch, downgrade data compatibility and removal without touching user files.

### AC-33 · P1 · Validation

A small functional suite cannot establish P99 or equivalence. Paired totals alone cannot identify McNemar significance.

08 L166–172 · 10 L96–112 · 11 L597–601 · [Supporting reference](https://www.statsmodels.org/stable/generated/statsmodels.stats.contingency_tables.mcnemar.html)

- **Decision.** Preregister independent units, discordant pairs, equivalence margins, workload mix, censoring and confidence intervals. Keep a hidden holdout.
- **Acceptance test.** Recompute all metrics from redacted raw records with failures retained. Split calibration by session and task type.

### AC-34 · P1 · Calibration

Unfiltered Guide clicks are biased labels. Top-five token probabilities and a quantile do not imply accepted-click safety.

09 L62–64 · 10 L87–94 · 11 L260,408–412 · [Supporting reference](https://arxiv.org/abs/2612.06972v1)

- **Decision.** Use confirmed intended target regions, independent labels, held-out acceptance risk and shift validation. Keep approval independent of confidence.
- **Acceptance test.** Evaluate tiny controls, nearby destructive controls, new app/DPI and uncertain refinements. Report coverage, abstentions, accepted semantic errors and intervals.

### AC-35 · P1 · Roadmap

Some mandatory gates precede the live surfaces required to run them. Guide before safety and Android policy after input would invert dependencies.

06 L134–148 · 08 L166 · 10 L234–246 · 11 L597–601

- **Decision.** Track simulated and live gates separately. Tie authorization to demonstrated capabilities. Unavailable future tests remain pending.
- **Acceptance test.** Each milestone must produce versioned evidence and explicitly list deferred capabilities. No placeholder test counts as a live pass.

### AC-36 · P2 · Evidence

Launch history, model internals, reactions per second and sustained task speed are conflated.

01 L15–31,39–59 · 09 L12 · [Supporting reference](https://openai.com/index/meet-skydive/)

- **Decision.** Link dated primary sources, distinguish tier and benchmark, remove guessed transport and mark anecdotal observations.
- **Acceptance test.** Each numerical claim has platform, comparator, endpoint, source and date or a hypothesis label.

### AC-37 · P2 · Evidence

Cross-study transfers, mixed denominators and an incorrect GPU attribution can bias the design.

02 L35–61,69–82 · 05 L21,245,248 · 09 L13,26,71 · [Supporting reference](https://arxiv.org/abs/2610.31698v1)

- **Decision.** Use the paper ledger and the source corrections in this review. Preserve each study population and unit.
- **Acceptance test.** A second reader can recover the exact source, denominator, comparison and applicability of each release-driving claim.

### AC-38 · P2 · Protocol

The cache property count, magic byte order, import list and Markdown table are internally inconsistent.

08 L31–33 · 11 L98–126,246–250,282

- **Decision.** Use generated constants and schema examples. Fix table escaping in a future revision. Test startup order and check API return values.
- **Acceptance test.** All 19 fields round-trip in both owners and incompatible versions fail closed. Rendered tables retain column counts.

### AC-39 · P2 · Architecture

Different chapters prescribe different defaults and multiple sources of truth.

03 L51–53 · 06 L10–18,35,48,126 · 10 L6 · 11 L4–7

- **Decision.** Maintain one versioned release profile with historical options explicitly marked. Link rationale and contrary evidence.
- **Acceptance test.** Automated consistency checks cover server, stream mode, capture, voice, budgets and trace policy.

### AC-40 · P2 · Economics

Time savings, cognitive effort and security risk are combined without measurement. Tiny workflows may lose to manual execution.

10 L31–45,197–203,231 · 11 L14–18 · [Supporting reference](https://www.sciencedirect.com/science/article/pii/0005109883900468)

- **Decision.** Compare full manual and assisted tasks including setup, monitoring, corrections, abstention and learning. Separate time and self-rated effort.
- **Acceptance test.** Report paired median time, error severity, effort rating, intervention count and break-even reuse frequency by workflow.
