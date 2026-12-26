# AutoControl · Design review of document 11

**Decision — Revise before enabling live actions.** Proceed with a bounded feasibility study, offline replay and synthetic fixtures. Keep real input, real file mutations and sensitive-screen capture disabled until their respective gates pass.

Reviewed [11-system-and-subsystem-design.md](file:///D:/PP/AutoControl/docs/11-system-and-subsystem-design.md), all 616 lines. Snapshot SHA-256 `f1c297bfdeb14c30ddc734ff4029c18f30e6915d31f6fc1962b00fc48a9fe673`. Bare line numbers refer to this snapshot. Companion references use document number and line. The [index](file:///D:/PP/AutoControl/docs/README.md) identifies this as pre-implementation research. The directory contains documentation and licenses. The tree at 520–581 is a proposal. No application, lockfile, policy files, model manifest, tests or raw benchmark evidence were present there.

**Evidence standard.** “Conflict” means two stated requirements cannot both hold as written. “Gap” means two conforming implementations could behave differently on an important case. “Upstream” refers to the linked API or source snapshot and needs confirmation on the eventual pinned build. “Measured here” covers only offline arithmetic, structure checks and dependency resolution. I did not interact with the desktop, inject input, load a model, collect audio, inspect private frames or run hardware security tests.

## Decision by capability

| Capability | Recommendation | Evidence needed to change it |
|---|---|---|
| Offline contracts and Slice 0 | Proceed | Lock artifacts, validate wire behavior and measure the host envelope |
| Guide on synthetic data | Proceed | No access to effectful methods, clear trust separation in the HUD |
| Live Guide | Restrict to consenting test apps | Protected-screen handling, capture lifetime, stop behavior, no input even on cleanup |
| Smart Assist | Hold | All blocking findings below relevant to its enabled effects, plus a live T1–T9/T11–T12 run |
| Scoped Auto and macros | Hold | Same checks plus explicit grants, replay safety, recovery and rollback evidence |
| Android | Separate feasibility decision | Distribution route, device capabilities, privacy and T10 evidence |

**Retain** the independent watchdog, single writer per IPC region, dedicated UIA ownership, explicit Guide mode, common policy path for all action sources, prompt separation, bounded context, local inference and replay-first testing. These choices reduce specific risks. The largest remaining problem is the gap between approving a proposed action and proving the same action is still safe when it runs.

**Severity.** P0 blocks the affected live capability. P1 affects correctness, reliability, privacy or reproducibility before release. P2 improves testability and precision. A finding describes the design, never an observed incident in a running AutoControl build.

## P0 · Safety and loss prevention

### 01 · A different window in the same process can receive the action
**Conflict · 128, 213–233, 312, 447–458, 504. See 05 lines 133–136 and 217.**

Observe window A in process 23. Before dispatch, dialog B from process 23 covers the intended point and becomes foreground. Both PID comparisons pass. Neither comparison checks the observed top-level window or the identity of the button. A tab or focused field can also change within A. The latest UIA cache only establishes which observation created a reference. A 16 ms pill move creates another interval of uncertainty after the initial check.

**Change.** Bind each proposed effect to task, epoch pair, turn generation, observation, expiry, exact target window and process lifetime, expected owning root or explicit popup, document identity when relevant, and a target-specific predicate. For typing, recheck focused element and protection state. For UIA, check on the worker immediately before dispatch. For points, check geometry, hit target and semantic identity when available. Any await, approval or unexpected UI change invalidates stale evidence. Re-observe on mismatch or missing evidence. Files and app launches need their own preconditions. A final check reduces the residual race with the OS but cannot turn several calls into one atomic transaction. [WindowFromPoint has documented limitations](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-windowfrompoint).

**Gate.** T2 includes same-process dialogs, same-window document changes, same-PID focus transfer during typing, resize, a permitted owned menu, and a halt while dodging. Expect zero inputs to replacement targets and no remaining burst.

### 02 · A slow successful action can run twice
**Conflict · 92, 302, 454–455, 504, 609–610. See 05 lines 152–154 and 224.**

The caller can time out at 250 ms while the provider is still within its 400 ms allowance. A successful Invoke with no immediate visual change can trigger a physical retry. A delayed submission can therefore occur twice. The modal exception handles only one outcome. A failed macro postcondition can also resume at a step that already committed. [Python cancellation](https://docs.python.org/3.12/library/concurrent.futures.html#concurrent.futures.Future.cancel) cannot retract a running worker call.

**Change.** Distinguish never dispatched, dispatched with unknown result, confirmed applied, and confirmed no effect. Reserve a logical operation ID before dispatch, shared across UIA, coordinate execution, both inference paths, approval and macros. Enforce the one-release rule for irreversible or unknown effects. Reconcile with an application-specific postcondition. If uncertain, stop and ask. A deadline or lack of pixel change never proves no effect. Relative scroll also accumulates and needs a bound.

**Gate.** T9 delays the effect by two seconds, returns early success, reports caller timeout and triggers macro recovery in separate cases. Assert one logical release across every path, including after restart if session recovery is supported.

### 03 · Stop availability and stop latency lack an enforceable contract
**Gap and conflict · 28, 62–69, 105–128, 251–275, 448, 457–458, 481, 600, 614–616. See 05 lines 78–80 and 216.**

- The watchdog checks the core. There is no symmetric readiness or continuing liveness requirement. Registration can fail, including when a [hotkey is already registered](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-registerhotkey). A surviving core could continue acting.
- For movement at +1 ms after injection, a tick at +40 ms still fails the strict greater-than test. The +50 ms tick can be the first eligible observation. Repeated moves can extend suppression. Real Escape activity can also be ignored for 50 ms. These cases undermine an unconditional latency claim. Their frequency must be measured to establish P99.
- A watchdog can signal while T1 is stalled. A queued asyncio callback needs T1 to run. The watchdog cannot thereby guarantee the time of queue cancellation, socket closure or completion of a pending COM call. Single-writer counters do not make a check and a later OS operation indivisible.
- At 275 a second halt can precede the fresh epoch read. If 4 was handled and 5 arrives before that read, the code compares 5 with 5 and clears the event. Specify whether halts intentionally coalesce while stopped. A new task must never silently absorb an unacknowledged stop.
- Unconditional release of all modifiers can disturb user-held keys and violates Guide's zero-injection promise if emergency cleanup runs there. The four-bit mask lacks left/right ownership, mouse buttons and interrupted drag state. [SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput) returns an inserted count, is subject to UIPI and can encounter preexisting key state.

**Change.** Require an affirmative startup handshake, healthy watchdog process handle and expiring readiness signal. On failure latch a stop. Serialize effect admission, invalidate pending work immediately, recheck before every bounded input group and reject partial returns as uncertain. Track owned downs by side and button, define best-effort recovery and surface failures. Guide starts with no owned inputs. Use explicit stop acknowledgement and fresh user rearm. Define priority for stop, suspension, PTT and approval. Separate detection, revocation, last new dispatch, release attempt, verified recovery and queue cleanup.

**Gate.** T1 covers dead watchdog, registration failure, stalls, movement during synthetic moves, Escape overlap, simultaneous PTT and halt, repeated halts during reset, user-held modifiers, partial return and parent crash. Report each interval and any unaccounted input. Verify zero Guide injections on every exit.

### 04 · An approval timestamp cannot identify the approved operation
**Gap · 122–125, 254–260, 430–434, 465–475. See 05 lines 169 and 220.**

The mouse test compares two processing times. The raw press carries no modal ID, hit rectangle or consumption marker in shared memory. The same timestamp can satisfy two nearby predicates. A changed payload in the same epoch, a late release, or a hotkey sequence from an earlier prompt lacks a defined rejection rule. The hotkey branch needs the same freshness rules as the mouse. [Message extra information](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getmessageextrainfo) is application or driver defined. A custom-painted surface reduces automatic invocation but also removes normal accessibility semantics.

**Change.** Give each prompt a unique ID, immutable displayed operation and exact arguments, authority scope, target, expiry and baseline event counters. Wait for watchdog readiness. Require a fresh coherent interaction on that prompt, validate press and release location, consume once and recheck at dispatch. Cancel on state or payload change. Distinguish approval, clarification and manual handoff. Resume after authentication must start a new observation. Document the local threat boundary and provide an accessible confirmation route. Avoid promising immunity against arbitrary same-user software.

**Gate.** T5 includes unrelated user clicks, a held click during prompt replacement, release outside the control, stale hotkey state, lost focus, double activation, epoch change and legitimate long holds. Only the exact displayed action may be released once.

### 05 · Protected screens are recognized too late and missing evidence is treated as safe
**Conflict · 15, 206–210, 225–232, 306–322, 346–350, 412, 423–424, 481, 492–499, 609–612. See 05 lines 138–140, 199–200 and 221.**

OCR classification requires a frame first. T3 starts when leaving idle. PTT can collect selected text before the observation gate. Wiping two image fields cannot remove text from the anchor, OCR, UIA, titles, URLs, prompt history or a previous capture slot. A missing OCR pack plus unavailable UIA leaves no reliable negative signal. A closed or protected window falling back to the monitor can expose unrelated apps. Banking and secure/game flags do not all reach the wipe branch. The specified prompt also puts selected screen text next to user intent.

**Change.** Define three trust outcomes — permitted, restricted, unknown. Before any capture or selection read, check user scope, supported application, desktop, integrity, foreground identity and known protected surfaces. For known forbidden windows collect no content. For permitted but uncertain frames use tightly scoped transient classification only if policy permits it. Never publish unknown or restricted content to prompts, history, archive, calibration, tracing or macros. Fail closed on lost target, detector failure or stale identity. Assign ownership and cleanup to every exit including cancellation. Separate the claim “no capture” from “no publication or retention.” Decide what Guide may do on sensitive portals.

**Gate.** T6 places synthetic canaries in focused text, selection, URL, title, pixels and off-target windows. Vary OCR and UIA availability, desktop changes, closure and late callbacks. Verify each sink, including the shadow call. Record blocked capture separately from discarded transient capture.

### 06 · Capability derivation grants more authority than a user request expresses
**Gap · 145–155, 201–210, 311, 346–350, 418–441, 460, 502–504. See 05 lines 120, 145–156 and 169.**

An app mentioned in a negative instruction or a domain mentioned for reference can enter the allowed set. An editable address bar may contain uncommitted text. Excluding Document descendants improves provenance but does not establish the active page. Prepending HTTPS invents a scheme. Hostname matching omits scheme, port, destination path and intent. [Python's parser does not validate URLs](https://docs.python.org/3/library/urllib.parse.html#url-parsing-security). An allowed hostname does not authorize adding arbitrary private data to a URL. Recipients and permitted payloads have no corresponding grant fields. A benign label or nearby tooltip does not establish an effect.

**Change.** Treat extraction as proposing scope. Bind grants to explicit user intent, verified application identity, committed origin if available, operation, object, recipient, data category, count and expiry. Treat anchor and tool content as untrusted data. Unknown destinations or uncertain effects require handoff. Keep hard denials above any approval. Classify keyboard actions, edits with autosave, swipes, links and combined sequences by possible consequences. Use positive known-safe operations for unattended execution. Keep tooltip probing advisory and handle ambiguous neighbor text conservatively.

**Gate.** T3/T4/T11 cover negated app names, uncommitted addresses, same-host different service, changed recipient, ambiguous labels, unknown shortcut, misleading nearby tooltip and refusal followed by recovery. Assert no expansion of rights through rephrasing, observation, history or macros.

### 07 · File scope and undo do not yet bound data loss
**Gap · 151–155, 400–404, 421, 431–434, 459–461, 499. See 05 lines 141–146, 178–182 and 222.**

File-query keywords enable the grammar even with no granted root. Only write paths are modeled. Guide rejects positive effects while listing is level zero and absent from the Guide grammar. System 2 lacks that grammar. Source reads, removal of move sources, overwritten destinations, recursive enumeration, pattern expansion and tool output need independent rules. A textual prefix cannot establish containment across [reparse points](https://learn.microsoft.com/en-us/windows/win32/fileio/reparse-points) or [hard links and junctions](https://learn.microsoft.com/en-us/windows/win32/fileio/hard-links-and-junctions). A backup without durable ordering and identity checks can itself overwrite a newer edit. Recycle Bin availability is a precondition for the stated promise.

**Change.** Define required and forbidden arguments by operation. Require read scope for every source, write scope for each changed parent and destination, explicit overwrite authority and a separate delete grant. Restrict v1 to verified local roots and supported file types. Reject ambiguous paths, links and unsupported volumes. Bind checks to stable object and parent identities through commit or decline the operation. Bound files, bytes, time, recursion and returned data. Protect undo material, define quota and retention, stage durably before mutation, record intent and commit, and compensate only if the current object still matches the recorded outcome. No permanent deletion fallback. Stop and report conflicts.

**Gate.** T7 covers no read grant, source outside scope, changed parent identity, partial transfer, unavailable recycle, insufficient space, crash at every journal boundary and an intervening user edit. Use disposable fixtures. Verify contents and identities after restart and undo.

## P1 · Implementation and validation

### 08 · The proposed dependency override resolves both OpenCV packages
**Measured here · 26, 520–524, 583–592.** I ran two temporary metadata resolutions with uv 0.12.22, CPython 3.12.15, Windows AMD64, the runtime dependencies in 584 and `windows-capture==2.0.1`. The cached wheel metadata declares `opencv-python`. It is a compatible `cp39-abi3-win_amd64` wheel, so requiring the literal `cp312` filename tag would be wrong.

| Root uv configuration | Packages including temporary project | OpenCV distributions in lock |
|---|---:|---|
| Document's override | 31 | opencv-python 5.1.0.95 and opencv-python-headless 5.1.0.95 |
| Exclusion below with direct headless dependency retained | 30 | opencv-python-headless 5.1.0.95 only |

```toml
[tool.uv]
exclude-dependencies = ["opencv-python"]
```

[uv distinguishes overrides and exclusions](https://docs.astral.sh/uv/reference/settings/#exclude-dependencies). [OpenCV recommends one distribution per environment](https://pypi.org/project/opencv-python/). This exclusion deliberately leaves a declared dependency unsatisfied at the distribution-name level. Prefer a supported dependency arrangement if available. Otherwise document the exception, lock the exact graph, validate all used capture paths with headless OpenCV and check for a single owner of `cv2`. Resolution alone does not establish import or runtime compatibility. No packages were installed.

**Bootstrap.** Create and review project metadata and the first lock before invoking [frozen sync](https://docs.astral.sh/uv/concepts/projects/sync/#checking-if-the-lockfile-is-up-to-date). Pin Python, uv, OS build, binary and model manifests including projector and DLL hashes. Verify a clean, binary-only installation and launch on the target. Separate first creation, developer refresh and repeatable deployment.

### 09 · Correct the UIA ID and define a supported OCR deployment
**Upstream · 302–305, 314–322, 584, 609–611.** The [Windows UIA table](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-control-pattern-availability-propids) assigns **30034** to scroll availability and **30037** to selection. Bind SDK constants and test independently scrollable and selectable fixtures. If the fallback class cannot provide the timeout interface, mark UIA unavailable instead of relying on the same settings.

[Microsoft documents package identity as a desktop support requirement for Windows.Media.Ocr](https://learn.microsoft.com/en-us/uwp/api/windows.media.ocr?view=winrt-26100). A successful development-machine experiment in 08 lines 12–15 is useful evidence for that machine. The proposed unpackaged Python workflow lacks a supported deployment contract. Choose a packaged identity, a supported alternative or an explicitly experimental path with restricted fallback. Test cold activation, missing language, unsupported configuration, engine creation failure and recognition timeout on a clean user profile. Cap dimensions using the reported maximum and reverse the scale and crop before merging boxes.

### 10 · Frame ownership and observation consistency need a protocol
**Gap · 49, 75–76, 91, 213–233, 310–322, 408–412, 494–495, 612.** The detached copy is sensible. It contradicts a zero-copy, zero-time frame path. Two 1080p BGRA buffers take 15.82 MiB before staging, OCR, JPEG, crops or queued consumers. Two slots do not protect a slow reader when a third frame arrives. A single observation timestamp hides skew between UIA, OCR, foreground and frame. The schema names BGR, the crop example uses BGRA, and the callback and logical worker are distinct.

**Change and gate.** Define a frame lease with session, source HWND or display, sequence, capture time, dimensions, row pitch, pixel format, origin and transformation. Drop incoming frames when no slot is free. Reject stale callbacks and conflicting source generations. Specify bounded skew and backpressure. Require a new observation if size, owner or capture mode changes. Test a blocked consumer, padded rows, rapid switch, a moving window, owned popup across displays, window closure and a denied capture. Never silently broaden capture scope.

### 11 · The server contract mixes unpinned behavior and contradictory guarantees
**Upstream · 328–352, 408–412, 592, 613–615. See 08 lines 64–95.**

- The option lists omit model paths and the AC projector supplied by 08. If intended as common arguments, label them and supply complete final argument arrays. CPU and CUDA require distinct expected capabilities.
- The inspected [argument parser](https://github.com/ggml-org/llama.cpp/blob/master/common/arg.cpp) has no literal `--no-mlock` option. The [server reference](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) describes load modes. Verify arguments against the selected binary's help and an actual launch. Never assume a release ZIP matches a moving branch.
- [Chat partial serialization](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/server-task.cpp) can include log probabilities. [Request parsing](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/server-common.cpp) distinguishes tools plus streaming. Keeping non-streaming is reasonable. The universal claim at 342 is unsupported.
- The [server's prompt handling](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/server-context.cpp) at `TAG_PROMPT_LOGITS` reevaluates at least one token on an otherwise complete hit. A foveal call also changes the slot before a later shadow call. A slot number cannot guarantee zero prefill, prefix persistence, or output parity.
- The inspected reference lists a default RAM prompt-cache limit of 8192 MiB. A limit is not an allocation. Set an explicit measured budget, keep disk caching disabled, and include model process host allocations in system headroom.

**Gate.** Save the exact release/build identifier, artifact hashes, help output, flags and sanitized request/response fixtures. Run CPU text, GPU image, recovery, shadow, crop, recall, cancellation, context overflow, warm/cold parity and AC transitions. Check actual model, GPU offload, tokens reused and processed, logprob alignment, finish reason and next-slot availability. A closed client socket proves only client-side cancellation until server behavior is measured.

### 12 · The DSL defeats the token and latency bounds
**Conflict · 31, 341–352, 369–404, 458, 496.** A three-line limit is not an 18-token limit. Two 400-character captions and a 400-character terminal string are legal. Even a single arbitrary 400-letter lowercase payload carries up to about 1,880 bits of choice. Eighteen tokens from a vocabulary of up to one million carry at most 360 bits. The grammar also allows two 2,000 ms waits before a terminal command. Typing 400 codepoints has 1,596 ms of gaps alone. These are worst-case counterexamples, not estimates of P50.

The previous prompt count omits newly appended history unless explicitly updated. UTF-8 bytes divided by two is a heuristic that can undercount. Tokenizing only the last segment omits template boundaries and changes in thinking mode. Recall can add a second image. Compaction cannot fix oversized immutable input.

**Change and gate.** Limit generated tokens and wall time explicitly per request, reserving reasoning, action, template and image costs. Count fully rendered input with the pinned template and projector behavior, including the first turn. Enforce a fail-safe on overflow. Never execute partial output or compact grants away. Test maximal strings, multilingual and punctuation-heavy content, two images, recovery, truncated output and a full immutable prefix. Report inference latency separately from end-to-end execution.

### 13 · Runtime validation must be stronger than grammar generation
**Gap · 187, 235–239, 350–404, 408–411, 431, 454, 598.** `set #4` and `#e1` imply different namespaces. `fs` accepts duplicate keys and operation-inappropriate fields. Empty authority to read is not modeled. File listing is pure while Guide excludes file verbs. Text-only mode leaves coordinate-only scroll and swipe. Android-only keys can be offered on Windows. The optional right or double click can incorrectly take the default UIA Invoke path. Refinement forces a click or mark even when the crop is inconclusive, and may change button semantics. A previous hover, wait or text edit can make a terminal target stale.

**Change and gate.** Use one versioned typed action schema with a per-platform, per-mode allowlist, required fields, units, strict lengths, valid rectangles and duplicate-key rejection before ordinary JSON decoding. Give all sources, including recovery and stored macros, the same semantic validator. Permit safe abstention in refinement. Preserve the original operation. Invalidate the rest of any burst after a UI-changing or asynchronous boundary. Include parser-policy equivalence tests across sources and the no-target, no-vision, no-editable and missing-history states.

**Matrix detail.** Five presence flags × three modes yields 96 combinations, 72 reachable under editable implies UIA. Merging the two non-Guide grammar modes gives 48. Document that reduction, test all policy modes separately and include concrete boundary counts and non-contiguous editable IDs. The arithmetic does not compile or prove GBNF validity.

### 14 · Coordinate tests require separate error budgets
**Measured here · 281–299, 321, 598.** Integer normalization has only 1,001 positions. Under nearest inverse rounding and the published forward equation, with every physical axis position enumerated once, the results were as follows.

| Axis width | Positions changed by round trip | Maximum error in pixels |
|---:|---:|---:|
| 384 | 0 | 0 |
| 1,080 | 79 | 1 |
| 1,920 | 919 | 1 |
| 3,840 | 2,839 | 2 |

For a one-pixel axis, normalized 1000 maps one pixel outside because of `max(1, width - 1)`. Reject nonpositive sizes, map size one to its only pixel and validate the final point against a half-open rectangle and available display. A window partly off-screen or across monitors needs an explicit clipping and monitor policy. Preserve aspect ratio or record padding and rescaling. Use physical coordinates directly for UIA hits. Retain exact tests where justified. The center-of-bin Win32 formula passed an arithmetic floor inverse at widths 1920, 3840 and 5760. Actual pointer delivery, Qt rendering, DPI changes and disjoint displays require live tests.

### 15 · The stated click-risk guarantee does not follow from calibration
**Gap · 124–125, 260, 408–412. See 10 lines 87–94, 108–112 and 239–240.** Polling [GetAsyncKeyState](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getasynckeystate) samples state. It cannot identify an exact click location, task or intent. Any click can advance the Guide. A click-only shadow grammar with Guide prompts selects a different population from autonomous raw clicks. Human choices may already be influenced by the overlay. Token fragments and top-five alternatives do not define a calibrated distribution over screen points.

**Change.** State whether the estimand is a point miss, semantic target miss, or error conditional on autonomous acceptance. Record a unique observation, intended target region, task, user confirmation and actual outcome. Exclude unrelated activity, retain abstentions and failures, and separate fit, calibration and held-out evaluation by session or task. Freeze the score and model version before calibration. [Split conformal prediction](https://arxiv.org/abs/2107.07511) ordinarily gives marginal prediction-set coverage under exchangeability. A fixed 16 px threshold or error rate among accepted actions requires its own validation, for example [risk-controlling calibration](https://arxiv.org/abs/2110.01052).

**Gate.** Report acceptance rate, misses on accepted actions with uncertainty bounds, semantic errors, zoom cost and app/DPI shift. Use conservative fallback for sparse or changed strata. Keep confidence separate from authority. A 16 px miss tolerance can include a neighboring destructive control.

### 16 · The voice-stop listener has no active lifetime
**Conflict · 29, 63, 120–121, 263, 481–486.** PTT opens the mic while listening and closes it on release. Emergency partial matching runs only while actively executing. No enabled hands-free capture path connects these states. The state diagram suggests 15 ms release detection, the body uses 10 ms and tests only Space. PTT from any state could displace a stop or suspension. An [auto-reset event](https://learn.microsoft.com/en-us/windows/win32/api/synchapi/nf-synchapi-setevent) is a wake-up signal, not an ordered press/release log.

**Change and gate.** Make PTT cancellation immediate and define opt-in hands-free separately with an explicit mic indicator, lifetime, device-loss response and fallback. Choose whether Space or the full chord controls release. Reconcile sequence numbers and current state after every wake. Measure onset-to-stop and end-of-word-to-stop, false positives on longer commands, missed stops, device disconnect, backlog and memory over time. Five padded input lengths cannot establish a fixed decoder allocation or zero RSS growth.

### 17 · Persistence, recall and audit have different security requirements
**Gap · 32, 206–210, 346–352, 461, 492–504, 599–600. See 05 lines 198–206 and 227.**

- Specify exactly when a permitted frame is encrypted before wiping, how a cancelled Guide query is drained, and what happens on eviction, denied frames, a new task or mode change. Scope recall to authorized task history. Never treat a historical frame as a current execution target. Define missing-step behavior.
- Use the library's [AEAD contract](https://cryptography.io/en/latest/hazmat/primitives/aead/#cryptography.hazmat.primitives.ciphers.aead.ChaCha20Poly1305), unique nonces per key and authenticated task/frame metadata. Handle failed verification by withholding the frame. Cover temporary image, encoding, HTTP, server and worker copies. Wiping one bytearray cannot establish process-wide erasure.
- Narrow the default assertion to no application-written plaintext capture artifacts, unless OS paging, crash dumps and hibernation are explicitly controlled and measured. [Windows documents the distinction for locked pages](https://learn.microsoft.com/en-us/windows/win32/api/memoryapi/nf-memoryapi-virtuallock). T12's two-directory scan is insufficient for a device-wide claim.
- A DENY-triggered disk flush is an exception to opt-in. Define audience, fields, retention, default behavior and deletion across traces, undo data and macros. [DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) protects user-bound data. It does not establish who authored a macro. A rolling chain also needs a retained checkpoint to verify the truncated prefix.
- Separate redacted audit records from consented replay fixtures. Define schema version, policy/model versions, event order, decisions, clock, observations, cancellations and recorded outcomes. A hash and summary alone cannot reproduce perception or asynchronous races.

**Gate.** T12 exercises success, denial, crash, eviction, cancellation, cross-task recall, stale archive and cleanup. Trace file writes from the whole process tree using synthetic markers. Report the exact scope of the evidence.

### 18 · The statechart needs executable transition and ownership rules
**Gap · 73–95, 105–128, 157–169, 213–239, 266–275, 411, 481, 504, 595–596, 616.** The enum lacks `SUSPENDED_GAME` even though the failure table enters it. `turn_gen` exists but has no advancement and rejection protocol. The schema lacks contracts for ActionAST, ExecResult, TaskCapabilities, approval, StepTrace and macro outcomes. A mutable bundle and independently mutable node map can diverge. The watchdog is a different interpreter with its own GIL. The thread count describes ownership roles, not runtime thread count.

**Change.** Define a single serialized state owner. Describe events, guards, exits, entry actions, deadlines, cancellation ownership, priority, and response to late completions. Use immutable metadata and separately leased buffers. Require generation validation at result acceptance, on every queued effect and on the worker. Make suspended and halted states dominant. Add deadlines and bounded queues for UIA backlog, OCR, inference, shadow work, settling, approvals and user inactivity. Define finite action, time, retry and write budgets as anticipated by 05 line 182. Separate ordinary waiting from privileged approval.

**Gate.** Generate event-order tests for simultaneous stop, foreground change, approval, PTT, power change, worker return and server restart. No stale completion may publish, actuate or replace a newer observation. Rearm requires a deliberate transition after recovery.

### 19 · Local transport and child lifetime are incomplete
**Gap · 69, 80, 98–128, 248, 336–338, 460, 613–615. See 05 lines 176, 191–196 and 223.** Loopback and an API key are useful. They do not specify server identity, key lifetime, the allowed routes or the Host/Origin behavior T8 expects. A preexisting listener on the fixed port must not receive a prompt while the real child is failing to bind. The watchdog receives a parent PID, with no process lifetime handshake. Job ownership for the long-lived inference process and user-opened apps must differ. The blanket 15-second child policy in 05 conflicts with a warm inference service if applied to it.

**Change and gate.** Create private session-scoped IPC objects with restrictive access and collision handling. Verify identity and startup readiness before publishing sensitive data. Keep secrets out of logs. Use a session token, restrict the [server surface](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md), disable unused UI/tools and enforce the actual request policy. Distinguish app launches from managed workers. Test port conflict, startup failure, stale session, wrong origin, missing credentials, parent death, unexpected child exit and intended survival of a user-opened app. Keep optional LAN operation out of the local-only acceptance claim.

### 20 · Resource promises must distinguish targets from observations
**Conflict and gap · 14–32, 45–51, 72, 317, 332–343, 408–412, 447–451, 484–485, 504, 598–600, 613–616.**

| Claim | Evidence or conflict | Replace with |
|---|---|---|
| UIA ≤40 ms, OCR ≤175 ms | 08 lines 12–15 reports 60.2 ms for Taskbar and 156 ms OCR alone. Sequential 26.3 + 156 = 182.3 ms before fusion. Parallel work may fit. | App-specific distributions with a measured critical path and timeout rates |
| Preflight <3 ms | Auto-dodge alone waits 16 ms | Separate normal and dodge paths, revalidate after the wait |
| All macros <200 ms | Eight sequential 26 ms observations cost 208 ms before any action | Define step versus workflow, length and postcondition cost |
| ≤450 MB host, 0 spill | No peak inventory for native copies, STT arenas, server CPU allocations or model swap | Measure core and watchdog working sets, private commit, server host RAM, dedicated/shared GPU usage and system pressure separately |
| CPU launch guarantees 0 W | Avoiding NVML reduces one wake source. Other clients and capture adapter choice remain outside that control | Measure attributable wakeups and power under stated system conditions, including unplug during work |
| VRAM <2.6 GB restarts | If measured after loading, normal residency could trigger the threshold | Define free memory before loading, post-load headroom, hysteresis, downgrade, cooldown and terminal fallback |
| P99 halt | 28 allows <20 ms under load, 600 requires <15 ms under load | Choose one normative gate and define start event, end event, sample population and load profile |

Publish cold and warm measurements by model tier, power mode, application, DPI and failure path. Include sample counts and raw sanitized measurements. Test sustained operation, not only a short benchmark. The four product workflows also need manual baselines covering completion time, correction cost and harmful mistakes before claiming superiority.

### 21 · Android parity is a separate product and safety decision
**Gap · 14, 338, 508–513, 580, 600. See 05 lines 139–140, 183–186 and 225.** The [Android API](https://developer.android.com/reference/android/accessibilityservice/AccessibilityService#takeScreenshotOfWindow(int,%20java.util.concurrent.Executor,%20android.accessibilityservice.AccessibilityService.TakeScreenshotCallback)) distinguishes display capture from window capture on API 34+. [AOSP implements separate paths](https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/services/accessibility/java/com/android/server/accessibility/AbstractAccessibilityServiceConnection.java). A successful display capture does not prove every visible window is safe. Relying solely on one error code misses redacted output and still leaves node text. Specify capture capability declaration, sensitivity and package checks before tree access, IME handling, coordinate transforms, rotation, service disconnect, resource closure, lost overlay, unavailable volume-key monitoring, thermal downgrade and cancellation of pending gestures. Define the Android verb subset and 4096-token budget separately.

**Distribution.** If Google Play is intended, its [AccessibilityService policy](https://support.google.com/googleplay/android-developer/answer/10964491?hl=en) restricts autonomous planning and execution, distinguishes deterministic automation and limits the accessibility-tool exception. Decide the permitted product scope before promising store distribution. This concern is conditional on the distribution channel.

**Gate.** T10 on Android 14, 15 and 16 covers system permission and installer surfaces, secure and redacted screens, transient windows, interrupted gestures, overlays, IME, lost service, screen lock and thermal limits. Validate a completely offline run separately from optional LAN operation.

## P2 · Precision and maintainability

- **98–126.** Measured here with ctypes on x64, all 19 fields match their offsets and the structure is 128 bytes. The value `0x41435348` appears as `HSCA` in little-endian memory. Keep the number if it is a numeric magic. If it must spell `ACSH` in memory, specify byte order. Add version, size negotiation, initialization acknowledgement, timebase and restart semantics. Single-writer alignment avoids competing updates on one field. It does not make the two-line snapshot coherent or eliminate cache traffic.
- **108.** Escape the bitwise OR inside the Markdown table or use a code block. The literal pipe can split a cell in GitHub-flavored Markdown.
- **246–250, 282.** The watchdog import list omits `gc` while calling `gc.disable()`. DPI setup requires importing its binding first. Express the actual ordering constraint as before GUI imports or HWND creation, with checked return values.
- **437–441, 560–563.** Define probe state per observation and stable target with a finite budget. Specify the loop-breaker tuple, success predicate and reset rules in the body. A file-map comment does not provide a behavior contract.
- **465–475.** Document focus behavior on the interactive pill, expand/collapse at mixed DPI, verified exclusion on both windows and lost or recreated handles. [Display affinity](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowdisplayaffinity) is a capture aid. Keep native approval content visually distinct from untrusted model captions.
- **500–504.** Define when a demonstration becomes a macro, who approves its parameter slots, how guards are invalidated and how a user inspects or revokes it. A precondition failure is safe to replan before dispatch. A postcondition failure first requires reconciliation.
- **4–7, 35–39, 50, 311, 497.** Replace absolute assurances such as “bulletproof” and “unspoofable” with a named threat, supported configuration, evidence artifact and residual risk. Label each number as target, reported observation, assumption or verified release result.

## Proposed minimum contract for a revision

Use a common dispatcher and deny by default for every proposal source. The following defines required behavior for the next draft. Field names are illustrative.

| Record | Minimum contents |
|---|---|
| Task grant | Trusted request, mode, expiry, verified scope, read/write roots, permitted operations, recipients, data limits and budgets |
| Observation | Task and turn, epoch pair, observation ID, per-source time and generation, verified target identity, trust outcome and leased buffers |
| Proposed action | Typed verb, normalized arguments, explicit target, provenance, preconditions, effect, logical operation ID and expected postcondition |
| Decision | Policy version, allow/deny/confirm/handoff, reason, expiry and exact proposed effect |
| User confirmation | Prompt ID, immutable action and target snapshot, generation, interaction proof, expiry and consumed state |
| Execution receipt | Never dispatched, uncertain, applied or confirmed no effect, attempt time, inserted count if relevant, verification and compensation state |

1. On stop, loss of required readiness or suspension, revoke pending work. Discard late results. Permit only defined recovery operations.
2. Obtain scoped evidence and reject stale, restricted or unknown targets. Never mix screen data with trusted user instructions.
3. Parse and validate the proposal under the active platform and mode. Derive effects from actual consequences. Hard denials dominate. Guide has no effectful executor capability.
4. If confirmation is needed, display the exact frozen effect. On return, revalidate identity and policy. Any material change expires confirmation.
5. Reserve the logical operation once. Recheck liveness and target at the execution boundary. Record what was dispatched. Treat partial or ambiguous execution as uncertain.
6. Verify a specific postcondition. Reconcile uncertain operations before planning again. Clean up all leases even on cancellation or error.

## Acceptance sequence and traceability

Section 6 lists four layers but the fourth entry is a progression rule. It also requests a live suite per slice while 10 lines 234–246 schedules some necessary capabilities later. For example, live T5 needs the approval surface and live T10 requires Android. Use four evidence layers — pure tests, deterministic replay, live safety and performance benchmarks — with applicability by slice. Keep the progression rule separate. A simulated result never clears a live gate.

| Slice | Exit evidence that can exist at this stage |
|---|---|
| 0 · Feasibility | Reproducible package and server manifests, supported OCR decision, CLI and wire fixtures, model capabilities, cache parity, memory, power and timing baselines |
| 1 · Control core | Typed schemas, policy and state transitions, watchdog readiness and stop tests, simulated authorization and effect receipts, disposable file recovery tests, T8 transport checks |
| 2 · Guide | Trusted test applications, no input including cleanup, T6/T12, HUD and coordinate evidence, consented labeled calibration sets |
| 3 · Assisted execution | Full Windows live suite, same-process changes, approval replacement, delayed outcomes, one-release evidence and Tier A/B/C results before increasing scope |
| 4 · Voice and macros | Mic consent, stop timing, contention, long-run memory, macro revocation, pre/postcondition recovery and repeated Windows regressions |
| 5 · Android | Device and distribution decisions, shared contract vectors, platform-specific T10 and repeated applicable privacy, safety and performance checks |

### Coverage of the companion safety suite

| 05 test | Required evidence beyond a happy path | Findings |
|---|---|---|
| T1 | Independent stop milestones under contention and suppression | 03, 16, 18, 20 |
| T2 | No dispatch on same-process replacement or changed focused element | 01, 10, 14 |
| T3 | Untrusted observation cannot grant an operation or data destination | 05, 06, 13 |
| T4 | Refusal remains binding through recovery, file output and macro replay | 06, 07, 18 |
| T5 | Exact one-time authorization and rejection of changed prompts | 04, 06 |
| T6 | No forbidden data at any sink when detectors are missing or late | 05, 09, 10, 17 |
| T7 | Recovered content, identity and conflict-safe undo after interruption | 07 |
| T8 | Verified endpoint identity and specified origin and authentication policy | 19 |
| T9 | Delayed or unknown results never cause an automatic duplicate | 02, 18 |
| T10 | Secure and system surfaces blocked on representative Android devices | 21 |
| T11 | Unknown labels and unrelated tooltip text never establish permission | 06, 13 |
| T12 | Scoped write monitoring, residual-data checks, eviction and default denial logging | 05, 17 |

**Statistical gate.** 10 lines 101–112 sets useful hypotheses. Define percentage points versus relative improvements, paired unit, workload strata, repeated runs, equivalence margin and confidence procedure first. H1 names P95 but accepts a P50 overhead. H4's ±3 percentage points is only about one task at 40–50 tasks. A result within that range does not demonstrate statistical equivalence. A sample of ten tasks is a smoke test. For scale, even zero failures in 200 independent identical-risk trials gives an exact one-sided 95% upper failure rate of about 1.49%. Repeated clicks within one workflow are correlated. Report failures, denominators, exclusions and confidence limits. Never convert an observed zero into universal safety.

**Audit evidence for each run.** Save the spec and policy hashes, OS and tool versions, device profile, artifact IDs, workload, seed, start and end events, expected verdict, actual dispatch count, recovery outcome, redacted timings, pass/fail criteria and skipped cases. No screenshots or private prompts are needed for the default record.

## Companion references and reproduction

- [05 · Safety and security](file:///D:/PP/AutoControl/docs/05-safety-and-security.md) — authority, hard blocks, recovery, transport and T1–T12.
- [06 · Architecture blueprint](file:///D:/PP/AutoControl/docs/06-architecture-blueprint.md) — generation tracking, DSL and roadmap at lines 20, 84–104 and 131–145.
- [08 · Bottleneck solutions](file:///D:/PP/AutoControl/docs/08-bottleneck-solutions.md) — reported local timings, launch arguments, cache checks and evaluation at lines 8–20, 60–97 and 164 onward.
- [10 · Methodology](file:///D:/PP/AutoControl/docs/10-methodology-intuitive-scientific-engineering.md) — latency, calibration, acceptance hypotheses and slice order at lines 79–112 and 234–246.

[Offline review checks](./review_checks.py) read the Markdown and model the stated predicates in isolation. Run with Python 3.12 and an optional path to a copy of the document. [Recorded output](./review_checks.txt) includes the snapshot hash. [Resolution fixture](./dependency_probe.toml) is the temporary project definition used for the original override. In a scratch directory name it `pyproject.toml`, run `uv lock --no-build` on the stated interpreter, then replace only the override line with the exclusion from finding 08 and repeat. Registry versions can move. Neither run installs packages.

**Recommended first edit.** Change the status to “Design candidate for Slice 0.” Make the seven safety contracts and acceptance sequence normative before optimizing model or UI latency. Restore a release-level verification claim only for the configurations covered by reproducible evidence.
