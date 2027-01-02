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

- Append new entries; do not rewrite history or invent past evaluations
- If a decision changes, set the old entry to `Superseded` and link the new one
- Keep entries short, with the rationale and the consequences
- Say "the operator", not a personal name or handle
- If `docs/af.md` or `docs/av.md` exists, run the weighted decision gate in `.cursor/rules/roadmap-progress.mdc` before writing a DEC
- When `docs/af.md` exists, evaluate the decision against the affected functions, including transitive dependencies and dependents
- A hurts verdict on a function of effective weight 4 or 5, or on a function that supports a transitive dependent of weight 4 or 5, blocks the entry: report it and ask. The operator may override explicitly; name the affected functions, the conflict, and the rationale in Consequences
- Critical conflicts take precedence. A conflict with a function of weight 3 or below may be recorded as a trade-off only after the critical gate is satisfied
- Unknown or insufficiently evidenced impact is not neutral
- A weighted AV score does not waive a mandatory, security, legal, or acceptance requirement
- If neither file exists, skip that check. If AV exists and AF does not, report the missing AF basis and do not claim the function-weight gate passed

## Entry template

---

### DEC-XXXX: Short decision title

- Date: YYYY-MM-DD
- Status: Proposed | Accepted | Deferred | Superseded | Rejected
- Related work: doc, source, or PR links. When `docs/af.md` or `docs/av.md` exists, name the file(s) checked and the evaluation date.
- Functions: IDs from `docs/af.md` (for example FP1, FC3), or none
- Weight impact: one verdict per function with its effective weight at evaluation time, direct or indirect impact, and rationale (for example FP1 w5 direct helps: ...; FC2 w2 indirect hurts via FP1 --> FC1 --> FC2: ...), or none
- Alternatives considered: options with their `docs/av.md` weighted score when AV exists, or none
- Human override: affected functions, conflict, and rationale, or none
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
- Human override: none
- Supersedes: none
- Superseded by: none

#### Context

New projects need a place for durable choices that are not slice narrative.

#### Decision

Record those choices here as numbered `DEC-XXXX` entries. Link them from slice notes and progress notes when relevant.

#### Consequences

Roadmap and progress stay focused on work status. Callers can find why a default or path exists without reading the full progress log.
