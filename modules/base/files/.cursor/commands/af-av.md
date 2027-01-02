# af-av

Interview the user and write `docs/af.md` (analyse fonctionnelle) and `docs/av.md` (analyse de la valeur) for the released product.

Read `.cursor/skills/af-av/SKILL.md` and follow it.

## Usage

- `/af-av` - create both files, or update them when they exist
- `/af-av check <slice or decision>` - check it against the weighted functions and their dependencies; optionally log the result in the slice `progress.md`
- `/af-av validate` - run the script only

## Tasks

1. Read README, roadmap and DECISIONS to pre-fill proposals.
2. Ask one block at a time: need, functions with definitions, weights (AI-assessed, human override), depends on, criteria, alternatives, cost/value, actions, risks.
3. Run `python3 .cursor/skills/af-av/scripts/af_av_check.py --write` to validate and regenerate the mermaid pieuvre.
4. Confirm the summary, then write `docs/af.md` and `docs/av.md` from the templates. Never overwrite without confirmation or a human weight.
