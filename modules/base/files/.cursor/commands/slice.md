# slice

Assess roadmap slice status and suggest what to work on next. Create a slice folder when asked.

Read `.cursor/skills/slice/SKILL.md` and follow it.

## Usage

- `/slice` — open slices, nearest milestone, ask which to work on
- `/slice N` — status for slice N only (completion, what's left, next step)
- Create a slice — ask Goal, Depends on, and **Done when** (defaults in the skill), then write `docs/slices/<N>/`

## Tasks

1. Read `docs/roadmap.md` (Goals and Status).
2. Read `docs/slices/<N>/slice.md` and `progress.md` for the target or open slices.
3. Pull related notes from `docs/DECISIONS.md` and `docs/slices/<N>/chat/current.md` when present (fallback: `.repo-kit/chat/current.md`).
4. Report incomplete / in progress / blocked, what's left, and the suggested next slice or next check.
5. Ask which slice to work on when the user did not already name one.
6. When creating a slice, ask what **Done when** includes before writing files. If `docs/af.md` or `docs/av.md` exists, offer the matching optional AF/AV check.
7. Before writing a DEC, if `docs/af.md` or `docs/av.md` exists, confirm the decision accords with those files.
