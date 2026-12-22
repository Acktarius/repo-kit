# chat-context-save

Create or update the repo-local chat context handoff.

Read `.cursor/skills/chat-context/SKILL.md` and follow it.

## Tasks

1. Read the recent chat and current task context.
2. Summarize only the durable, high-signal information needed to resume work.
3. If a slice is active, update `docs/slices/<N>/chat/current.json` and `current.md`. Otherwise update `.repo-kit/chat/current.json` and `.repo-kit/chat/current.md`.
4. Create a timestamped snapshot in the matching `sessions/` directory if this is a milestone, branch switch, or significant decision point.

## Rules

- Do not dump raw transcript.
- Keep only goal, constraints, decisions made, unresolved questions, relevant files, relevant commands, artifacts, next step, notes, and tags.
- Prefer compact wording.
- Preserve exact file paths and commands when known.
- Never log secrets, phone numbers, email addresses, or IP addresses (scrub/redact before write).
- If the chosen store does not exist, create the slice `chat/` directory, or instruct the user to run project init or migrate for `.repo-kit/chat/`.
