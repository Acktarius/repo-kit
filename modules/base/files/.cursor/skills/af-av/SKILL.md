---
name: af-av
description: >-
  Interview the user to produce docs/af.md (analyse fonctionnelle) and
  docs/av.md (analyse de la valeur) for the released product of this repo.
  Functions have a definition, an AI-assessed weight that humans can
  override, and a depends-on list that feeds a mermaid pieuvre. Use when the
  user runs /af-av, or asks to create, update, or review the functional
  analysis or value analysis.
---

# AF / AV interview

Produce two files in `docs/`, by asking questions one block at a time:

| File | Role |
| --- | --- |
| `docs/af.md` | Need, bete a cornes, function listing (definition, weights, depends on), mermaid pieuvre |
| `docs/av.md` | Criteria, alternatives, scoring, cost/value, improvement actions, roadmap, risks |

The **product** is the released product of this repo (what a user installs or runs), not the repo tooling.

Templates: `templates/af.md`, `templates/av.md`. Other skills (`slice`) read these files to gate slices and DEC writes, so keep the IDs stable.

## Before asking

1. Read `README.md`, `docs/roadmap.md`, `docs/DECISIONS.md` when present, to pre-fill proposals.
2. If `docs/af.md` or `docs/av.md` exists, read it and switch to update mode. Never overwrite without explicit confirmation; show a diff summary first.

## Interview (one block per turn, propose defaults)

1. **Need** (bete a cornes): Who uses the product? What does it act on? What is its purpose? Draft one sentence: "The product serves <user> by <action> on <object>." Confirm.
2. **Main functions (FP)**: what the product must do for the user. Propose from README; let the user add, drop, rename. Each gets a one-sentence **definition**.
3. **Constraint and service functions (FC)**: environment, security, privacy, cost, compatibility, aesthetics, legal, maintenance. Propose with definitions, then confirm.
4. **Weights**: the agent assesses a weight 1-5 per function (5 = critical) in `AI weight`, with a short rationale. The user may set `Human weight` on any row; the human value always wins. `Effective weight` = Human weight if set, else AI weight. **Forcing rule:** at most 20% of functions (rounded up, minimum 1) may have an effective weight of 5, and every AI-assessed 5 needs a rationale saying what breaks if the function fails. Rank functions first, then assign weights so 3 is the typical value. Show the table and ask for overrides.
5. **Depends on**: for each function list the IDs it depends on (other functions) and external elements (`EXT:user`, `EXT:os`, `EXT:network`, `EXT:regulation`, ...). Flag isolated functions and dependency cycles.
6. **Pieuvre**: run the script (see Validation) to regenerate the mermaid block between the `af-av:mermaid` markers. The table is the source of truth; never hand-edit the diagram.
7. **Criteria** (av): pick 4-8 criteria from the functions; weights come from Effective weight.
8. **Alternatives**: existing choices first, then 1-3 rivals (including "do nothing"). Score each criterion 1-5 and mark proposed scores.
9. **Cost and value**: rough cost per alternative (time, money, run cost); value = weighted score; compute value/cost.
10. **Actions, roadmap link, risks**: improvement actions mapped to function IDs; map to slices in `docs/roadmap.md` when present.

Stop after each block for confirmation. Do not invent user answers; mark agent proposals as `(proposed)`.

## Validation (script)

Before writing or after any edit to `docs/af.md`, run:

```bash
python3 .cursor/skills/af-av/scripts/af_av_check.py          # validate only
python3 .cursor/skills/af-av/scripts/af_av_check.py --write  # also refresh Effective weight and the mermaid block
```

It checks duplicate IDs, 1-5 weights, empty definitions, unknown `Depends on` IDs, dependency cycles, isolated functions, the weight-5 cap, missing rationale on AI 5s, and that `docs/av.md` criteria reference existing functions. Fix every ERROR before finishing; report WARNs to the user. Do not write files that fail validation.

## Weight rules

- AI weight is an assessment, not a decision. Give one line of rationale per function in the `Rationale` column.
- Humans can append or edit `Human weight` at any time; on update, never overwrite a non-empty Human weight. Re-assess only the AI weight, and report changes.
- Downstream files (`av.md`, slices, DEC checks) use Effective weight.

## Output rules

- Stable IDs: `FP1..`, `FC1..`; criteria `C1..`; alternatives `A1..`. Never renumber on update; mark deprecated instead.
- Mermaid node IDs equal function IDs. Edge direction: `A --> B` means A depends on B. Use `EXT_` prefix for external elements.
- Write both files only after the user confirms the final summary. Create `docs/` if missing.
- Written in English unless the user asks otherwise.
- No personal data: no names, hostnames, emails, IPs, secrets.
- Never write statuses that are not evidenced.

## Weighted check

`/af-av check` takes function IDs (or a slice or decision that lists them). Run `python3 .cursor/skills/af-av/scripts/af_av_check.py --functions FP1,FC3` to get the selected functions plus their dependencies and dependents with effective weights. Then give one verdict per row: helps, neutral, or hurts. A "hurts" on a weight 4-5 function, or on one that a weight 4-5 function depends on, blocks the decision unless the operator overrides explicitly. The gate itself lives in `.cursor/rules/roadmap-progress.mdc`.

## Using the files afterwards

When asked to check a slice or decision against AF/AV: list the function IDs it touches plus their dependencies (walk the Depends on column), confirm weights and links still hold, and report any conflict instead of writing the change. When the user asks for the check to be recorded, append one dated line to that slice's `progress.md` listing the function IDs checked and the result.
