---
name: chat-context
description: >-
  Summarize an active coding session into compact structured handoff context.
  When a slice is active, write under docs/slices/<N>/chat/. Otherwise write
  under .repo-kit/chat/. Use when the user asks to save chat context, write a
  session handoff, checkpoint progress, or prepare continuation for a future
  session.
---

# Chat context

Capture the active session into compact, continuation-focused context. Do not
dump the raw transcript.

## Output locations

Pick the store from the active work:

| When | Files |
| --- | --- |
| Slice **N** is active | `docs/slices/<N>/chat/current.json` and `current.md` |
| No slice is active | `.repo-kit/chat/current.json` and `current.md` |

Project-level store (also used for unscoped work):

| File | Role |
|------|------|
| `.repo-kit/chat/current.json` | Machine-readable state |
| `.repo-kit/chat/current.md` | Human-readable handoff |
| `.repo-kit/chat/sessions/` | Optional timestamped snapshots |
| `.repo-kit/chat/decisions/` | Optional durable decision notes |
| `.repo-kit/chat/archive/` | Optional archived handoffs |

Per-slice store:

| File | Role |
|------|------|
| `docs/slices/<N>/chat/current.json` | Machine-readable state for slice N |
| `docs/slices/<N>/chat/current.md` | Human-readable handoff for slice N |

`docs/slices/*/chat/` is gitignored. Durable project choices stay in
`docs/DECISIONS.md`, not in chat files.

Templates (schema reference):

- [templates/current.json](templates/current.json)
- [templates/current.md](templates/current.md)

Layout details: [references/layout.md](references/layout.md)

## Capture fields

Always capture:

- title
- timestamp
- goal
- constraints
- decisions made
- unresolved questions
- relevant files
- relevant commands
- artifacts
- next step
- notes
- tags

When a slice is active, put the slice number in `tags` (e.g. `slice-3`) and
name `docs/slices/<N>/` paths in `relevantFiles`.

## Rules

- Keep summaries compact and continuation-focused.
- Do not dump raw transcript.
- Preserve decisions, constraints, file paths, and next actions.
- Write machine-readable state to `current.json`.
- Write human-readable handoff to `current.md`.
- Create the slice chat directory when writing a per-slice handoff.
- Create optional timestamped snapshots in `.repo-kit/chat/sessions/` for
  project-level handoff. For a slice handoff, snapshot beside that slice as
  `docs/slices/<N>/chat/sessions/YYYYMMDD-HHMMSS-<slug>.json` and `.md` when
  the user asks to snapshot.

## Privacy — never log

**Never write any of the following into `.repo-kit/chat/` or
`docs/slices/*/chat/` files** (including `current.*`, `sessions/`,
`decisions/`, `archive/`), confirmations, or notes:

- Secrets: passwords, API keys, tokens, credentials, private keys, connection
  strings with credentials, `.env` values, auth headers/cookies
- Phone numbers
- Email addresses
- IP addresses (IPv4 or IPv6)

If the session needs the *fact* that something sensitive was used, redact it:
write a placeholder (e.g. `[REDACTED_TOKEN]`, `[REDACTED_EMAIL]`) or refer by
role/path only (`"API key from CI secret"`, `".env:DATABASE_URL"`). Strip
sensitive values from copied commands, logs, URLs, and error messages before
writing. When merging an existing handoff, remove any of the above if present.

## Workflow

1. Decide the store: active slice N → `docs/slices/<N>/chat/`; otherwise
   `.repo-kit/chat/`.
2. Read existing `current.json` / `current.md` in that store when present;
   merge forward rather than discarding prior handoff unless the user asks to
   reset. If slice chat is missing, a project-level handoff tagged for that
   slice may be merged once into the slice store.
3. Infer fields from the conversation and repo evidence (paths, commands run,
   decisions stated). Prefer concrete paths and short bullets. Scrub per
   **Privacy — never log** before writing.
4. Set `timestamp` to ISO-8601 UTC (e.g. `2026-07-24T21:08:00Z`).
5. Write `current.json` using the template schema (camelCase keys).
6. Write `current.md` using the template section layout.
7. When checkpointing or the user asks to snapshot, also copy both files to
   the matching `sessions/YYYYMMDD-HHMMSS-<slug>.json` and `.md`
   (`slug` from a short kebab-case title fragment).
8. Reply with a one-line confirmation: title, next step, and paths written
   (still no secrets/PII).

## Compactness

- One sentence (or short bullet list) per field group.
- `relevantFiles` / `relevantCommands`: only what the next session needs.
- `decisionsMade`: outcome + why in one line each.
- `nextStep`: a single actionable sentence.
