---
name: slice
description: >-
  Assess roadmap slice status from docs/roadmap.md, docs/slices/<N>/,
  docs/DECISIONS.md, and per-slice chat-context when present. Create a
  slice folder when asked. Use when the user runs /slice, asks what's
  next, whatsup, which slice to work on, names a slice to continue, or
  asks to add or create a slice.
---

# Slice status

Answer from the project's tracked plan and related notes. Keep the reply short.
Ask which slice to work on when more than one option is open.

`docs/roadmap.md` is goals and status only. Slice detail lives in
`docs/slices/<N>/`:

| Path | Role |
| --- | --- |
| `docs/slices/<N>/slice.md` | Goal, Depends on, Done so far, Done when |
| `docs/slices/<N>/progress.md` | Dated log of what was verified for this slice |
| `docs/slices/<N>/chat/` | Session handoff for this slice (`current.md`, `current.json`) |

## Inputs

Read only what is needed:

| Source | When |
| --- | --- |
| `docs/roadmap.md` | Always — Goals and Status table |
| `docs/slices/<N>/slice.md` | Target slice, or every open slice when choosing what is unblocked |
| `docs/slices/<N>/progress.md` | Target slice, or open candidates when **Next** is needed |
| `docs/DECISIONS.md` | `DEC-XXXX` linked from that slice or named in related progress |
| `docs/af.md` | If present — analyse fonctionnelle; used for the optional Done-when check and to gate DEC writes |
| `docs/av.md` | If present — analyse de la valeur; used for the optional Done-when check and to gate DEC writes |
| `docs/slices/<N>/chat/current.md` (and `current.json` if useful) | If present — notes for that slice |
| `.repo-kit/chat/current.md` (and `current.json` if useful) | Fallback when the slice chat folder is missing |

If a path is missing, say so and continue with what exists. Older projects may
still keep slice sections in `docs/roadmap.md` and a single `docs/progress.md`;
read those only when `docs/slices/<N>/` is absent. New slices always write
`docs/slices/<N>/`, even if older slices still live in the roadmap.

## Modes

### `/slice` (no number) — what's next

1. From the Status table, list open (⬜) slices in order.
2. Read each open slice's `slice.md` for **Depends on**. Name the smallest incomplete slice that is unblocked (depends-on satisfied).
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

1. Read `docs/slices/N/slice.md` (Goal, Depends on, Done so far, Done when, pitfalls).
2. Assess: **not started** / **in progress** / **done** / **blocked** (missing dependency or DEC).
3. What's left: unchecked **Done when** items, minus what `progress.md` already recorded.
4. Related notes: pull only matching bullets from that slice's progress, DECISIONS, and chat-context.
5. Suggest the immediate next check or task for that slice. If blocked, say what must land first.
6. If the user already asked to work on it, stop after the assessment and the first next step — do not expand into other slices unless they ask.

### Create a slice

When the user asks to add, create, or schedule a slice (including moving a Later bullet onto the plan):

1. Ask for the slice number (next unused integer), a short title, the **Goal**, and **Depends on**.
2. Ask what **Done when** includes. Propose this default list and let the user keep, drop, or add items:

   - meaningful unit tests
   - lint and format tools
   - (optional) sub-agent code review
   - (optional) security review
   - (optional) human code review
   - (optional, only if `docs/af.md` exists) slice matches analyse fonctionnelle
   - (optional, only if `docs/av.md` exists) slice matches analyse de la valeur

   Defaults stay in unless the user drops them. Optional reviews and AF/AV checks stay out unless the user opts in. Propose an AF or AV check only when that file exists. Accept extra checks the user names (a live run, a doc tick, a protocol test).
3. After the user confirms, create:

   - `docs/slices/<N>/slice.md` with Goal, Depends on, Done so far, and the confirmed **Done when** bullets
   - `docs/slices/<N>/progress.md` using the same entry shape as the existing slice progress files
4. Add a Status row in `docs/roadmap.md` (⬜, title linked to `slices/<N>/slice.md`).
5. Add a pointer row in `docs/progress.md` to `slices/<N>/progress.md`.
6. Do not invent ✅. Do not write personal data.

If the user has not confirmed the **Done when** list, stop after the question.

## Rules

- Prefer the slice.md and roadmap wording over inventing new requirements.
- Do not dump entire files into the chat; summarize.
- Never invent ✅ — only the Status table and progress evidence count.
- Respect `no-personal-data`: no names, hostnames, emails, or IPs in any write-back.
- If the user finishes work in-session, remind them to tick the roadmap, append that slice's progress, and add a DEC when CLI/path/default/format changed (see `.cursor/rules/roadmap-progress.mdc`).
- Before any `DEC-XXXX` write: if `docs/af.md` or `docs/av.md` exists, read the file(s) that exist and confirm the decision accords with them. If it conflicts, do not write the DEC; report the conflict and ask. If a file is absent, skip that check.
