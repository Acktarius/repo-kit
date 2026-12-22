# Chat handoff layout

Project-local handoff store created by `scripts/init.sh` when the `base`
module is installed. Per-slice handoff is created when a slice is active.

```text
.repo-kit/
  version             # installed repo-kit layout version
  chat/
    current.json      # live machine-readable state (no active slice)
    current.md        # live human-readable handoff (no active slice)
    sessions/         # optional timestamped snapshots
    decisions/        # optional durable decision notes
    archive/          # optional archived handoffs

docs/slices/<N>/
  slice.md            # Goal, Depends on, Done so far, Done when
  progress.md         # dated verification log for this slice
  chat/               # gitignored session handoff for this slice
    current.json
    current.md
    sessions/         # optional timestamped snapshots
```

Durable CLI / path / default / format choices for the whole project stay in
`docs/DECISIONS.md`.

## JSON keys

Use camelCase keys matching `templates/current.json`:

`title`, `timestamp`, `goal`, `constraints`, `decisionsMade`,
`unresolvedQuestions`, `relevantFiles`, `relevantCommands`, `artifacts`,
`nextStep`, `notes`, `tags`.

Array fields hold short strings. Prefer paths relative to the repo root.

Never store secrets, phone numbers, email addresses, or IP addresses in any
`.repo-kit/chat/` or `docs/slices/*/chat/` file. Redact before write; see
`SKILL.md` → Privacy.
