---
name: af-av
description: >-
  Interview the user to produce docs/af.md (analyse fonctionnelle) and
  docs/av.md (analyse de la valeur) for the released product of this repo.
  Functions have a definition, an AI-assessed weight that humans can
  override, and a depends-on list that feeds a mermaid pieuvre. Use when the
  user runs /af-av, or asks to create, update, evaluate, or review the
  functional analysis or value analysis.
---

# AF / AV interview

Produce two files in `docs/`, by asking questions one block at a time:

| File | Role |
| --- | --- |
| `docs/af.md` | Need, bete a cornes, function listing (definition, weights, depends on), mermaid pieuvre |
| `docs/av.md` | Criteria, alternatives, scoring, cost/value, improvement actions, roadmap, risks |

The **product** is the released product of this repo (what a user installs or runs), not the repo tooling.

Templates: `templates/af.md`, `templates/av.md`. Other skills (`slice`) read these files to gate material decisions and retained solutions, so keep the IDs stable.

AF is the design spine: stable function IDs, definitions, AI-proposed weights, human overrides, effective weights, and dependencies. AV compares solutions using criteria traceable to AF. Humans retain final authority. Never silently change a human weight, and never accept an unresolved critical conflict.

## Before asking

1. Read `README.md`, `docs/roadmap.md`, `docs/DECISIONS.md` when present, to pre-fill proposals.
2. If `docs/af.md` or `docs/av.md` exists, read it and switch to update mode. Never overwrite without explicit confirmation; show a diff summary first.

## Interview (one block per turn, propose defaults)

1. **Need** (bete a cornes): Who uses the product? What does it act on? What is its purpose? Draft one sentence: "The product serves <user> by <action> on <object>." Confirm.
2. **Main functions (FP)**: what the product must do for the user. Propose from README; let the user add, drop, rename. Each gets a one-sentence **definition**.
3. **Constraint and service functions (FC)**: environment, security, privacy, cost, compatibility, aesthetics, legal, maintenance. Propose with definitions, then confirm.
4. **Weights**: the agent assesses a weight 1-5 per function (5 = critical) in `AI weight`, with a short rationale. The user may set `Human weight` on any row; the human value always wins. `Effective weight` = Human weight if set, else AI weight. **Forcing rule:** at most 20% of functions (rounded up, minimum 1) may have an effective weight of 5, and every AI-assessed 5 needs a rationale saying what breaks if the function fails. Rank functions first, then assign weights so 3 is the typical value. Show the table and ask for overrides.
5. **Depends on**: for each function list the IDs it depends on (other functions) and external elements (`EXT:user`, `EXT:os`, `EXT:network`, `EXT:regulation`, ...). `A --> B` means A depends on B. Flag isolated functions and dependency cycles. External elements are not weighted functions.
6. **Pieuvre**: run the script (see Validation) to regenerate the mermaid block between the `af-av:mermaid` markers. The table is the source of truth; never hand-edit the diagram.
7. **Criteria** (av): pick 4-8 criteria from the functions. Prefer one AF function per criterion. Weights come from Effective weight; if a criterion maps to several functions, its weight is the maximum of those Effective weights, and a function ID must not appear in more than one criterion.
8. **Alternatives**: existing choices first, then 1-3 rivals (including "do nothing"). Score each criterion 1-5. Mark proposed scores `(proposed)`. Leave a score blank or `unknown` when evidence is missing; never treat a blank as zero.
9. **Cost and value**: rough cost per alternative (time, money, run cost). Weighted total = sum of (raw score × criterion weight) over scored criteria. Value = that weighted total. Compute value/cost only when the weighted total is complete.
10. **Actions, roadmap link, risks**: improvement actions mapped to function IDs; map to slices in `docs/roadmap.md` when present.

Stop after each block for confirmation. Do not invent user answers; mark agent proposals as `(proposed)`.

## Validation (script)

Before writing or after any edit to `docs/af.md` or `docs/av.md`, run:

```bash
python3 .cursor/skills/af-av/scripts/af_av_check.py          # validate only; never modifies files
python3 .cursor/skills/af-av/scripts/af_av_check.py --write  # refresh Effective weight and the mermaid block
```

Validation-only mode reports stale stored `Effective weight` values (`Human weight` if present, otherwise `AI weight`) and does not write. `--write` may refresh those derived Effective weights and the marked mermaid block. It never overwrites `AI weight` or `Human weight`.

The script checks stable function IDs, duplicates, required columns, malformed rows, integer weights 1-5, empty definitions, unknown `Depends on` IDs, dependency cycles, isolated functions, the weight-5 cap, missing rationale on AI 5s, AV criteria with missing or unknown function references, AV weights that disagree with the AF mapping, double-counted functions across criteria, and weighted totals when `docs/av.md` contains them. Fix every ERROR before finishing; report WARNs to the user. Do not write files that fail validation.

If `docs/af.md` is missing, the script reports that the AF basis is absent. If `docs/av.md` is also present, it does not treat the function-weight gate as passed.

## Weight rules

- AI weight is an assessment, not a decision. Give one line of rationale per function in the `Rationale` column.
- Humans can append or edit `Human weight` at any time; on update, never overwrite a non-empty Human weight. Re-assess only the AI weight, and report changes.
- Downstream files (`av.md`, slices, DEC checks) use Effective weight.
- Weights are priorities, not proof of correctness. A weighted score never waives a mandatory requirement, security requirement, legal constraint, or acceptance criterion.

## Output rules

- Stable IDs: `FP1..`, `FC1..`; criteria `C1..`; alternatives `A1..`. Never renumber on update; mark deprecated instead.
- Mermaid node IDs equal function IDs. Edge direction: `A --> B` means A depends on B. Use `EXT_` prefix for external elements.
- Write both files only after the user confirms the final summary. Create `docs/` if missing.
- Written in English unless the user asks otherwise.
- No personal data: no names, hostnames, emails, IPs, secrets.
- Never write statuses that are not evidenced.

## Weighted check

`/af-av check` takes function IDs (or a slice or decision that lists them). Run:

```bash
python3 .cursor/skills/af-av/scripts/af_av_check.py --functions FP1,FC3
```

The script prints the selected IDs, then cycle-safe transitive dependencies and, separately, transitive dependents, with effective weights, immediate Depends-on / Dependents links, Critical-gate, the critical function that causes the gate, and a dependency path. It does not walk the rest of the connected component. External elements stay out of the function-weight table.

Then give one verdict per listed function: **helps**, **neutral**, **hurts**, or **unknown**, with rationale and evidence. Distinguish direct impact from indirect impact. Unknown or insufficiently evidenced impact stays `unknown`; do not rewrite it as `neutral`.

Critical-gate is structural exposure, not proof that a solution is harmful. A negative impact needs explicit human approval when it affects:

- a function whose effective weight is 4 or 5; or
- a function that supports a transitive dependent whose effective weight is 4 or 5.

Critical conflicts take precedence. No low-weight trade-off can authorize acceptance while a critical conflict remains unresolved. Low-weight trade-offs are allowed only after the critical gate is satisfied. An explicit human override must name the affected functions, the conflict, and the rationale.

The gate itself lives in `.cursor/rules/roadmap-progress.mdc`.

## Material solutions and decisions

When `docs/af.md` exists, evaluate every material retained solution or decision against the affected functions, including indirect impacts. This is mandatory. It is not an optional slice Done-when checkbox.

A material decision or retained solution includes choices that affect architecture, dependencies, security or privacy, behaviour, interfaces, compatibility, cost, or operational constraints. Trivial implementation details do not need a DEC entry.

Required workflow:

1. Before accepting a material solution, identify the directly affected functions.
2. Inspect their transitive dependencies and dependents (`--functions`).
3. Evaluate helps / neutral / hurts / unknown with rationale and evidence.
4. Apply the critical-conflict gate.
5. Record accepted assessments in the slice `progress.md` (append-only).
6. Create or update a DEC only when a durable decision record is appropriate.
7. Recheck material changes to previously evaluated solutions.
8. Before marking a slice complete, confirm its retained material solutions have recorded evaluations.

Record:

- function IDs
- effective weights at evaluation time
- direct versus indirect impact
- verdict and rationale or evidence
- alternatives considered when applicable
- trade-offs or explicit human overrides
- the AF/AV files used, and a revision or date when available

Keep updates append-only. Do not rewrite old decisions or fabricate past evaluations.

Missing files:

- Neither AF nor AV exists: keep the existing non-AF/AV workflow.
- AF exists, AV is absent: evaluate AF impacts; do not invent AV scores.
- AV exists, AF is absent: do not claim a function-weight gate passed; report the missing AF basis.

## Using the files afterwards

When asked to check a slice or decision against AF/AV: list the function IDs it touches, walk transitive dependencies and dependents, confirm weights and links still hold, and report any conflict instead of writing the change. Record accepted checks by appending a dated entry to that slice's `progress.md`.
