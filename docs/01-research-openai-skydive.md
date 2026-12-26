# 01 — Research: How OpenAI Skydive Was Developed & How It Works

**Last updated:** December 24, 2026  
**Primary Sources:** OpenAI *"Meet Skydive"* (Dec 14, 2026), *Addendum to the GPT-6 Astra System Card: GPT-6.1 Terra* (Skydive Appendix & Table 15), OpenAI acquisition of Software Applications Inc. (Oct 2025), and independent benchmark evaluations (`MiniSkydive` / `DuplexCUA-Bench` / `Skydive-Neo`, Dec 2026).

---

## 1. Development History & Team Origins

OpenAI Skydive emerged from two converging initiatives:

### A. Native OS Interface Track (The *Sky* Acquisition)
* **2023:** **Ari Weinstein**, **Conrad Kramer** (co-creators of *Workflow*, acquired by Apple in 2017 to become *Apple Shortcuts*), and **Kim Beverett** founded **Software Applications Incorporated** to build **Sky**—a floating natural-language AI interface deeply integrated into macOS to observe the screen and control native desktop apps.
* **October 2025:** OpenAI acquired Software Applications Incorporated to merge native desktop UX and OS-level control into ChatGPT. Ari Weinstein took leadership of OpenAI's **Frontier Interfaces / Computer Use** group.
* **December 14, 2026:** OpenAI launched **Skydive** inside the ChatGPT desktop app (initially Apple Silicon macOS, expanding to Windows; gated to ChatGPT Pro and Business Premium tiers).

### B. Model & Research Track
1. **Operator / Early Computer-Using Agent (CUA):** Operated inside a remote cloud virtual browser using a turn-based loop (*screenshot → upload → think → click → screenshot*).
2. **GPT-6 Astra → GPT-6.1 Terra (Oct 2026):** Terra is a fast, cost-efficient production model in the GPT-6 family (1.05M context window, 128K output, \$1/M input, \$5/M output) tuned for visual reasoning and computer use.
3. **Full-Stack Co-Design:** OpenAI states Skydive's latency reduction stems from cumulative breakthroughs across **pre-training, reinforcement learning, post-training, and inference optimization**—fusing continuous visual streams, raw audio tokens, reasoning, and low-level OS actions into a single low-latency pipeline.

---

## 2. How Skydive Works

### A. Continuous Full-Duplex Streaming (No Screenshot Loops)
* **Live Video Transport:** Streams a continuous live video feed of the user's desktop over **WebRTC-style transport** instead of uploading discrete snapshots per turn. The model retains temporal grounding—observing animations, loading bars, and cursor feedback continuously.
* **Direct Audio Token Ingestion:** Raw microphone audio streams directly into the model as audio tokens without waiting for a separate ASR → LLM → TTS waterfall. Users can speak, redirect, or interrupt mid-sentence while the agent is actively clicking or typing.
* **Two Performance Tiers:**
  * **Default Tier:** **17× faster** action response time than ChatGPT's prior screenshot-loop computer use on the same model.
  * **Fastest Tier:** **26× faster** response time (reportedly reaching ~178–200 ms latency and up to ~300 actions/minute).

### B. Local Desktop Execution Hub & Overlays
* **Privileged Local Broker:** The ChatGPT desktop app hooks into OS-level **Screen Recording**, **Microphone**, and **Accessibility** APIs (native OS capture and event frameworks such as `ScreenCaptureKit` / `CGEvent` on macOS and native Windows APIs).
* **Structured Low-Level Actions:** Cloud inference streams back pixel-grounded mouse clicks, keystrokes, shortcuts, and scrolling executed via a software-controlled cursor.
* **Non-Destructive Visual Overlays:** Skydive can paint pointers, highlight boxes, simple drawings, and text annotations directly onto the user's screen for collaborative guidance without seizing the mouse.

### C. Measured Performance (Official & Third-Party Benchmarks)
* **OSWorld 2.1 (OpenAI report):** End-to-end task completion dropped from **~11 minutes down to ~2 minutes** (~5× wall-clock speedup) with **"similar accuracy"** to legacy computer use (exact percentage withheld by OpenAI).
* **Independent Academic Evaluations (Dec 2026):**
  * **Skydive-Arena (`arXiv:2612.35593`):** Closed-source Skydive scored **814.7 / 1000** overall (vs. 453.0 for best open-source `MiniSkydive` and 226.8 for `Open-Skydive`).
  * **DuplexCUA-Bench (`arXiv:2612.32416`):** Passed **78.4%** (462/589) of English full-duplex voice tasks (**74.1%** Web, **85.0%** macOS).
  * **Synthesized-Voice OSWorld-Verified (`arXiv:2612.36607`):** Estimated ~**51.76%** spoken accuracy (vs. ~60.00% text input).

---

## 3. Safety Architecture & Red-Teaming Results

Because Skydive runs at high velocity as the signed-in user across native local apps, OpenAI deployed a **synchronous, two-tier inline safety stack** documented in the *GPT-6.1 Terra System Card Addendum*:

1. **Tier 1 — Fast Activation Probes & Topical Classifiers (Table 15):**
   * Biological: **90.3%** recall (vs. 94.6% legacy)
   * Cybersecurity: **90.2%** recall (vs. 90.6% legacy)
   * Misalignment: **82.1%** recall (vs. 80.7% legacy)
   * Auto-review: **95.2%** recall
2. **Tier 2 — Low-Latency Reasoning Escalation:** Flagged actions escalate synchronously to a secondary reasoning verifier (reaching **99.6%** recall on misalignment) before execution.
3. **Human-in-the-Loop Controls:** Instant local override (moving mouse, pressing `Esc` twice, typing, or clicking Stop) + mandatory user confirmation before irreversible actions (file deletion, sending messages).
4. **Red-Teaming Reality Check:** 18 human red teamers spent ~400 hours testing indirect prompt injection (malicious text in web pages, emails, PDFs, CSS) and scams/phishing, producing **31 initial findings**. After safeguard updates, **24 were retested**: **16 no longer reproduced**, **2 partially reproduced**, and **6 still fully reproduced** harm.
5. **Privacy:** Live video frames and mic audio are stated not to be stored/saved during sessions (with standard exceptions for prompt transcripts and safety-flagged events).

---

## 4. What OpenAI Did *Not* Disclose (Relevant to Our Build)

* Exact video FPS / dynamic frame-sampling schedule and visual token compression ratio.
* Proprietary KV-cache eviction / sliding-window mechanics used to stay within the ~200 ms latency budget over long video sessions.
* Exact prompt-level action schemas and OS-specific fallback logic between Accessibility trees and raw pixel grounding.
