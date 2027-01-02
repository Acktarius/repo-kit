# af-av

Interview the user and write `docs/af.md` (analyse fonctionnelle) and `docs/av.md` (analyse de la valeur) for the released product.

Read `.cursor/skills/af-av/SKILL.md` and follow it.

## Usage

- `/af-av` - create both files, or update them when they exist
- `/af-av check <slice or decision>` - evaluate it against the weighted functions, their transitive dependencies and dependents, and the critical-conflict gate; record accepted assessments in the slice `progress.md`
- `/af-av validate` - run the script only (no file writes)

## Tasks

1. Read README, roadmap and DECISIONS to pre-fill proposals.
2. Ask one block at a time: need, functions with definitions, weights (AI-assessed, human override), depends on, criteria, alternatives, cost/value, actions, risks.
3. Run `python3 .cursor/skills/af-av/scripts/af_av_check.py` to validate. Use `--write` only to refresh derived Effective weight values and the mermaid pieuvre. Never overwrite AI weight or Human weight.
4. Confirm the summary, then write `docs/af.md` and `docs/av.md` from the templates. Never overwrite without confirmation or a human weight.
5. When `docs/af.md` exists, material retained solutions and decisions need a recorded AF evaluation before they are accepted. Follow the weighted check and critical-conflict gate in the skill.
