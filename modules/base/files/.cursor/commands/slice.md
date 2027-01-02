# slice

Assess roadmap slice status and suggest what to work on next. Create a slice folder when asked.

Read `.cursor/skills/slice/SKILL.md` and follow it.

## Usage

- `/slice` — open slices, nearest milestone, ask which to work on
- `/slice N` — status for slice N only (completion, what's left, next step)
- Create a slice — ask Goal, Depends on, and **Done when** (defaults in the skill), then write both `docs/slices/<N>/slice.md` and `docs/slices/<N>/progress.md`

## Tasks

1. Read `docs/roadmap.md` (Goals and Status).
2. Read `docs/slices/<N>/slice.md` and `progress.md` for the target or open slices. If a slice folder exists and `progress.md` is missing, create it.
3. Pull related notes from `docs/DECISIONS.md` and `docs/slices/<N>/chat/current.md` when present (fallback: `.repo-kit/chat/current.md`).
4. Report incomplete / in progress / blocked, what's left, and the suggested next slice or next check.
5. Ask which slice to work on when the user did not already name one.
6. When creating a slice, ask what **Done when** includes before writing files. After confirm, write both `slice.md` and `progress.md` in that slice folder. If `docs/af.md` exists, ask which function IDs the slice serves. If `docs/af.md` or `docs/av.md` exists, offer the matching optional AF/AV match check. When `docs/af.md` exists, evaluation of material retained solutions is still mandatory.
7. Before writing a DEC, if `docs/af.md` or `docs/av.md` exists, run the weighted decision gate from `.cursor/rules/roadmap-progress.mdc`. A hurts verdict on a weight 4-5 function, or on a function that supports a transitive weight 4-5 dependent, blocks the DEC unless the operator overrides explicitly.
