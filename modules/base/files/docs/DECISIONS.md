# Decisions Log

Status: Active  
Scope: File locations, CLI options, defaults, and operational choices for this project.

## How to use this file

Create a new entry whenever the project changes or confirms:

- where a file is written or read
- a CLI option or its default
- a compatibility or rollout choice
- an output format that callers depend on

Guidelines:

- Append new entries; do not rewrite history
- If a decision changes, set the old entry to `Superseded` and link the new one
- Keep entries short, with the rationale and the consequences
- Say "the operator", not a personal name or handle
- If `docs/af.md` or `docs/av.md` exists, run the weighted decision gate in `.cursor/rules/roadmap-progress.mdc` before writing a DEC
- A conflict with a function of effective weight 4 or 5 (or one such a function depends on) blocks the entry: report it and ask. The operator may override explicitly; record it in Consequences
- A conflict with a function of weight 3 or below is allowed; record the trade-off in Consequences
- If both files are absent, skip that check

## Entry template

---

### DEC-XXXX: Short decision title

- Date: YYYY-MM-DD
- Status: Proposed | Accepted | Deferred | Superseded | Rejected
- Related work: doc, source, or PR links. When `docs/af.md` or `docs/av.md` exists, name the file(s) checked.
- Functions: IDs from `docs/af.md` (for example FP1, FC3), or none
- Weight impact: one verdict per function with its effective weight (for example FP1 w5 helps; FC3 w3 neutral), or none
- Alternatives considered: options with their `docs/av.md` weighted score, or none
- Supersedes: DEC-XXXX or none
- Superseded by: DEC-XXXX or none

#### Context

#### Decision

#### Consequences

---

### DEC-0001: Example — replace or delete

- Date: 2026-01-01
- Status: Accepted
- Related work: [roadmap.md](roadmap.md), [slices/0/progress.md](slices/0/progress.md)
- Functions: none
- Weight impact: none
- Alternatives considered: none
- Supersedes: none
- Superseded by: none

#### Context

New projects need a place for durable choices that are not slice narrative.

#### Decision

Record those choices here as numbered `DEC-XXXX` entries. Link them from slice notes and progress notes when relevant.

#### Consequences

Roadmap and progress stay focused on work status. Callers can find why a default or path exists without reading the full progress log.
