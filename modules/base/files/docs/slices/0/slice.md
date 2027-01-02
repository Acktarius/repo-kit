# Slice 0 — First verified slice

- **Goal:** one concrete outcome the operator can check.
- **Depends on:** none.
- **Done so far:** nothing yet (replace as work lands).
- **Done when:** bullet list of checks that prove this slice is finished. At slice creation, `.cursor/skills/slice/SKILL.md` asks which of these to keep:
  - meaningful unit tests
  - lint and format tools
  - (optional) sub-agent code review
  - (optional) security review
  - (optional) human code review
  - (optional, if `docs/af.md` exists) slice matches analyse fonctionnelle
  - (optional, if `docs/av.md` exists) slice matches analyse de la valeur

When `docs/af.md` exists, record AF evaluations of retained material solutions in [progress.md](progress.md) before marking this slice done. That evaluation is required even if the optional match checks above are dropped.

Record each verified check in [progress.md](progress.md). Link any [DEC-XXXX](../../DECISIONS.md) this slice creates.
