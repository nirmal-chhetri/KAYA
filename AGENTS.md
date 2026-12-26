# Working on KAYA

The project and product name is **KAYA**.

Start with the task's acceptance case and the relevant contract. [The index](docs/README.md) routes to design owners. Use [the offline checks](docs/13-engineering-and-verification.md) for admission and replay. Look up research only when a decision depends on it.

- Keep one change independently testable. State the expected outcome and failure case before editing. Preserve independent assertions. If a requirement changes, explain why the old assertion no longer applies.
- Keep `kaya/core` free of native, UI, device, network and model imports. Pass observations in as values. A proposal, a healthy heartbeat or a resource fit grants no authority.
- Default tests use synthetic data. No live input, capture, audio, model launches, downloads, system preference changes or deliberate resource exhaustion in the offline suite. Use the corresponding chapter 11 gate before adding a live experiment.
- Check external APIs against the selected release. Record artifact source, version, hash and a capability probe before relying on a new dependency. Do not silently relax a timeout, quota or safety rule to make a test pass.
- Reproduce a failure, narrow it to a contract, then make the smallest supported change. When a fix fails, collect new evidence before repeating it.
- From the repository root with Python 3.12 run `python -B -S -m unittest discover -s tests/unit -v`. Report checks run, remaining gaps and any changed boundaries. A simulated pass cannot certify a live adapter.
