# 01 — Skydive research and implications for AutoControl

**Revised December 26, 2026.** This chapter separates published product behavior, independent benchmarks and design hypotheses. Neither product timings nor benchmark results are AutoControl measurements.

## 1. Timeline and source boundaries

* **October 2025.** OpenAI [announced the acquisition of Software Applications Incorporated](https://openai.com/index/openai-acquires-software-applications-incorporated/), the team behind Sky. This provides background on native desktop interaction.
* **December 14, 2026.** The [Skydive announcement](https://openai.com/index/meet-skydive/) describes the desktop experience, response-time comparison and the GPT-6.1 Terra evaluation.
* **December 18, 2026.** The announcement was updated for Windows availability. See the [support article](https://help.openai.com/en/articles/20001745-using-skydive-on-mac-and-windows) for product-specific usage and permissions. Keep later availability separate from launch conditions.

## 2. Interaction and performance

The launch material describes live desktop video during action execution and a stream of audio tokens. This motivates overlapping perception and interaction. AutoControl starts with approved observations and PTT. A separate command recognizer and a local quantized model have different failure and latency characteristics. The public account does not establish a particular transport protocol or Windows input API.

| Endpoint | Published observation | Interpretation for the project |
|---|---|---|
| Visual reaction | [17× default and 26× fastest](https://openai.com/index/meet-skydive/) relative to the stated ChatGPT computer-use baseline | Measure time from new information to a correct response separately from throughput. |
| Task duration | [About 2 minutes versus 11 minutes](https://openai.com/index/meet-skydive/) on the reported task comparison | Compare whole tasks with the same start state, outcome labels and failure accounting. |
| Collaborative interaction | [MiniSkydive and Arena](https://arxiv.org/abs/2612.35593v1) | Keep arena points, benchmark success and latency distinct. |
| Voice tasks | [DuplexCUA-Bench](https://arxiv.org/abs/2612.32416v2) includes 462 passes among 589 selected English tasks, from a larger English evaluation of 695. | Report exclusions and test interruptions, side-talk and corrections separately. |
| Speech and grounding | [Skydive-Neo](https://arxiv.org/abs/2612.36607v1) includes synthesized speech and a different model and deployment setup. | Test target microphones, accents, proper names and real endpoint delay. |

### Local comparison boundary

The [December 26 Windows probes](./12-slice0-hardware-feasibility-results.md) measured 675.2 ms for warm visual prefill and a 32.0 ms mean for short speech decodes. Neither starts at an unexpected screen change or ends at a verified response. For a comparable local reaction test, timestamp the change, the first correct visible guidance and the verified outcome separately. Record interrupted and incorrect trials alongside successes. Use [chapter 10](./10-methodology-intuitive-scientific-engineering.md) for the step clock.

## 3. Safety evidence

The [Terra addendum, pages 52–54](https://deploymentsafety.openai.com/gpt-6-1-terra/gpt-6-1-terra.pdf#page=52) reports separate tier evaluations. Read the following figures in the context of their respective tests.

1. **Tier 1 — Fast Activation Probes & Topical Classifiers (Table 15):**
   * Biological: **90.3%** recall (vs. 94.6% legacy)
   * Cybersecurity: **90.2%** recall (vs. 90.6% legacy)
   * Misalignment: **82.1%** recall (vs. 80.7% legacy)
   * Auto-review: **95.2%** recall
2. **Second tier.** The 99.6% figure is from a separate offline evaluation. It cannot represent combined end-to-end protection or a measured local policy guarantee.
3. **Red-team results.** Of 31 initial findings, 24 were retested, six reproduced fully and two partially. The retest denominator cannot establish the probability of a successful attack in everyday use.
4. **User control.** Measure time to halt, side effects already submitted and clean recovery. Fast detection alone is insufficient.
5. **Privacy.** Distinguish media retention from transcripts, summaries, actions and logs. Apply the [local collection policy](./05-safety-and-security.md) to every sink.

---

## 4. What OpenAI Did *Not* Disclose (Relevant to Our Build)

* Exact video FPS / dynamic frame-sampling schedule and visual token compression ratio.
* Cache reuse, eviction behavior, per-frame costs and effective context under sustained interaction.
* Exact prompt-level action schemas and OS-specific fallback logic between Accessibility trees and raw pixel grounding.
