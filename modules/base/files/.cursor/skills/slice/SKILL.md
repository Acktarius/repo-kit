---
name: slice
description: >-
  Assess roadmap slice status from docs/roadmap.md, docs/slices/<N>/
  (slice.md and progress.md), docs/DECISIONS.md, and per-slice
  chat-context when present. Create a slice folder with both slice.md
  and progress.md when asked. Use when the user runs /slice, asks what's
  next, whatsup, which slice to work on, names a slice to continue, or
  asks to add or create a slice.
---

# Slice status

Answer from the project's tracked plan and related notes. Keep the reply short.
Ask which slice to work on when more than one option is open.

`docs/roadmap.md` is goals and status only. Slice detail lives in
`docs/slices/<N>/`. Every slice folder has both `slice.md` and
`progress.md`. Create them together.

| Path | Role |
| --- | --- |
| `docs/slices/<N>/slice.md` | Goal, Depends on, Done so far, Done when |
| `docs/slices/<N>/progress.md` | Dated log of what was verified for this slice — required in every slice folder |
| `docs/slices/<N>/chat/` | Session handoff for this slice (`current.md`, `current.json`) |

## Inputs

Read only what is needed:

| Source | When |
| --- | --- |
| `docs/roadmap.md` | Always — Goals and Status table |
| `docs/slices/<N>/slice.md` | Target slice, or every open slice when choosing what is unblocked |
| `docs/slices/<N>/progress.md` | Always with the matching `slice.md`. If the folder exists and this file is missing, create it before assessing |
| `docs/DECISIONS.md` | `DEC-XXXX` linked from that slice or named in related progress |
| `docs/af.md` | If present — analyse fonctionnelle; material retained solutions must be evaluated against it, and DEC writes are gated on it |
| `docs/av.md` | If present — analyse de la valeur; used when comparing alternatives, and DEC writes are gated on it when AF is also present |
| `docs/PARK.md` (or a `PARK.md` path named in related notes) | If mentioned or available — open questions and decisions not yet made |
| `docs/slices/<N>/chat/current.md` (and `current.json` if useful) | If present — notes for that slice |
| `.repo-kit/chat/current.md` (and `current.json` if useful) | Fallback when the slice chat folder is missing |

If a path is missing, say so and continue with what exists, except
`docs/slices/<N>/progress.md`: when `slice.md` exists and `progress.md`
does not, write `progress.md` with the starter in **Create a slice**, add
the `docs/progress.md` index row if it is missing, then continue. Older
projects may still keep slice sections in `docs/roadmap.md` and a single
`docs/progress.md`; read those only when `docs/slices/<N>/` is absent. New
slices always write both files under `docs/slices/<N>/`, even if older
slices still live in the roadmap.

## Modes

### `/slice` (no number) — what's next

1. From the Status table, list open (⬜) slices in order.
2. Read each open slice's `slice.md` for **Depends on** and that slice's `progress.md`. If `progress.md` is missing, create it first. Name the smallest incomplete slice that is unblocked (depends-on satisfied).
3. Name the nearest **milestone** called out under Goals (e.g. MVP) and which open slices close it.
4. One short line per candidate: incomplete / in progress / blocked — and what's left (from **Done when** and progress **Next**).
5. End with a question: which slice to work on (suggest the default).

Example shape:

```text
Slice 3 is incomplete (handoff dwell still open).
Slice 4 closes the MVP milestone.
Open before that: 3, then 4.
Which one do you want to work on? (default: 3)
```

### `/slice N` — one slice

1. Read `docs/slices/N/slice.md` (Goal, Depends on, Done so far, Done when, pitfalls) and `docs/slices/N/progress.md`. If `progress.md` is missing, create it first.
2. Assess: **not started** / **in progress** / **done** / **blocked** (missing dependency or DEC).
3. What's left: unchecked **Done when** items, minus what `progress.md` already recorded.
4. Related notes: pull only matching bullets from that slice's progress, DECISIONS, PARK, and chat-context.
5. Suggest the immediate next check or task for that slice. If blocked, say what must land first.
6. If `docs/af.md` exists, note whether retained material solutions have recorded AF evaluations. Missing evaluations are unfinished work.
7. If the user already asked to work on it, stop after the assessment and the first next step — do not expand into other slices unless they ask.

### Create a slice

When the user asks to add, create, or schedule a slice (including moving a Later bullet onto the plan):

1. Ask for the slice number (next unused integer), a short title, the **Goal**, and **Depends on**. If `docs/af.md` exists, also ask which function IDs the slice serves and show their effective weights.
2. Ask what **Done when** includes. Propose this default list and let the user keep, drop, or add items:

   - meaningful unit tests
   - lint and format tools
   - (optional) sub-agent code review
   - (optional) security review
   - (optional) human code review
   - (optional, only if `docs/af.md` exists) slice matches analyse fonctionnelle
   - (optional, only if `docs/av.md` exists) slice matches analyse de la valeur

   Defaults stay in unless the user drops them. Optional reviews and the optional AF/AV match checks stay out unless the user opts in. Propose an AF or AV match check only when that file exists. Accept extra checks the user names (a live run, a doc tick, a protocol test).

   When `docs/af.md` exists, evaluation of material retained solutions is mandatory even if the user drops the optional match checks. Before accepting such a solution, run `/af-av check` (or the weighted decision gate) and record the assessment. Do not require a DEC for trivial implementation details.
3. After the user confirms, create **both** files in the same step. Write `progress.md` even when nothing is verified yet; an empty log is the starting file.

   - `docs/slices/<N>/slice.md` with Goal, Depends on, Functions served (when `docs/af.md` exists), Done so far, and the confirmed **Done when** bullets
   - `docs/slices/<N>/progress.md` — required. Copy the entry shape from an existing slice progress file when one exists; otherwise use this starter:

```markdown
# Progress — slice <N>

Dated status notes for [slice.md](slice.md). Append; do not rewrite history. Protocol or API detail stays in topic docs, not here.

When this slice finishes, tick it in the [roadmap](../../roadmap.md) Status table and add an entry below. Mid-slice checkpoints are fine when something useful was verified.

## Entry shape

## YYYY-MM-DD — short title

One or two sentences: what this build does now.

### What changed

- …

### Checks

Commands or tests that passed (or what was skipped and why). Tick matching **Done when** bullets. When `docs/af.md` exists, record each accepted material solution: function IDs, effective weights at evaluation time, direct versus indirect impact, verdict (helps / neutral / hurts / unknown) with rationale or evidence, alternatives when applicable, trade-offs or explicit human overrides, and the AF/AV files used.

### Live result

Optional: what a real run showed. Redact secrets and personal data.

### Next

What remains for this slice, or which slice is next.
```

4. Add a Status row in `docs/roadmap.md` (⬜, title linked to `slices/<N>/slice.md`).
5. Add a pointer row in `docs/progress.md` to `slices/<N>/progress.md`.
6. Confirm `docs/slices/<N>/slice.md` and `docs/slices/<N>/progress.md` both exist. If `progress.md` is missing, write it before finishing.
7. Do not invent ✅. Do not write personal data.

If the user has not confirmed the **Done when** list, stop after the question. Wait for that confirm before creating the folder, `slice.md`, or `progress.md`.

## Rules

- Prefer the slice.md and roadmap wording over inventing new requirements.
- Do not dump entire files into the chat; summarize.
- Never invent ✅ — only the Status table and progress evidence count.
- Every `docs/slices/<N>/` has `slice.md` and `progress.md`. Create both together. A missing `progress.md` is a gap to fill before finishing.
- Respect `no-personal-data`: no names, hostnames, emails, or IPs in any write-back.
- If the user finishes work in-session, remind them to tick the roadmap, append that slice's progress, and add a DEC when CLI/path/default/format changed (see `.cursor/rules/roadmap-progress.mdc`). If `progress.md` is missing, create it before that reminder.
- When `docs/af.md` exists, evaluate every material retained solution against the affected functions, including transitive dependencies and dependents. Record accepted assessments in that slice's `progress.md`. Recheck material changes to a previously evaluated solution. Before marking the slice complete, confirm those evaluations are recorded.
- Before any `DEC-XXXX` write: run the weighted decision gate in `.cursor/rules/roadmap-progress.mdc` when `docs/af.md` or `docs/av.md` exists. A hurts verdict on a function of effective weight 4-5, or on a function that supports a transitive dependent of weight 4-5, blocks the DEC unless the operator overrides explicitly. Lower-weight trade-offs are allowed only after that critical gate is satisfied. Unknown impact is not neutral. If neither file exists, skip the gate. If AV exists and AF does not, report the missing AF basis and do not claim the function-weight gate passed.
- Keep progress and DEC updates append-only. Do not rewrite old decisions or invent past evaluations.
