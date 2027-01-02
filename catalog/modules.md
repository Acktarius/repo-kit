# Module catalog

Human-readable mirror of `modules/*/manifest.sh`.

## base

- **Description:** Minimal repository scaffolding
- **Depends:** —
- **Conflicts:** —
- **Provides:**
  - `.cursor/rules/plan-mode-safety.mdc`
  - `.cursor/rules/step-by-step.mdc`
  - `docs/step-by-step-guidance.md`
  - `.cursor/commands/chat-context-refresh.md`
  - `.cursor/commands/suggest-commit-message.md`
  - `.cursor/commands/crypto-security-review.md`
  - `.cursor/skills/chat-context/SKILL.md` (plus `templates/`, `references/`)
  - `.cursor/skills/suggest-commit-message/SKILL.md`
  - `.cursor/skills/crypto-security-review/SKILL.md` (persists to gitignored `.repo-kit/findings/`)
  - `.cursor/skills/af-av/SKILL.md` (plus `templates/`, `scripts/af_av_check.py`), `.cursor/commands/af-av.md` (writes `docs/af.md`, `docs/av.md`)
  - `.repo-kit/version`, `.repo-kit/chat/` scaffold (`current.json`, `current.md`, `sessions/`, `decisions/`, `archive/`)
  - `docs/repo-kit.md`, `docs/roadmap.md`, `docs/progress.md` (index), `docs/slices/<N>/` (`slice.md`, `progress.md`; gitignored `chat/`), `docs/DECISIONS.md`

## typescript

- **Description:** TypeScript/Node setup with package-preferences, Biome, scripts, docs, and CI
- **Depends:** `base`
- **Conflicts:** `cpp11`, `rust`
- **Provides:**
  - `.cursor/commands/package-preferences.md`
  - `.cursor/commands/biome-review.md`
  - `.cursor/skills/package-preferences/SKILL.md`
  - `.cursor/skills/biome-review/SKILL.md`
  - `.cursor/rules/code-comments.mdc`
  - `.biome.json`, `.gitattributes`, `.npmrc`, `tsconfig.json`
  - `.github/workflows/ci-check.yml`
  - `docs/typescript-standards.md`

## react

- **Description:** React conventions and React-specific Cursor skills
- **Depends:** `typescript` (and thus `base`)
- **Conflicts:** `cpp11`, `rust`
- **Provides:**
  - `.cursor/skills/react-standards/SKILL.md`
  - `docs/react-standards.md`

## security

- **Description:** Repo-aware security planning, review, findings, triage, remediation, and CI
- **Depends:** `base`
- **Conflicts:** —
- **Provides:**
  - `.cursor/commands/00-security-plan-hardening.md` through `05-security-triage-findings.md`
  - `.cursor/skills/security-hardening/SKILL.md`
  - `.cursor/rules/20-security-planner.mdc`, `30-security-reviewer.mdc`, and `40-security-triage.mdc`
  - `.github/workflows/security-check.yml`
  - `security/` threat-model, weakness-class catalog, surface inventory, findings, accepted-risk, schema, and template workflow
- **Preserves:** `security/findings-reviewed.json`, `security/accepted-risks.md`, `security/threat-model.md`
  (never overwritten by `init`/`sync`, even with `--force`; recreated when missing)

## contre-attaque

- **Description:** Lookback CVE/advisory applicability review (`/contre-attaque 3days`) with findings and coding-agent handoff
- **Depends:** `base`, `security`
- **Conflicts:** —
- **Provides:**
  - `.cursor/commands/contre-attaque.md`
  - `.cursor/skills/contre-attaque/SKILL.md` (plus `references/`, `scripts/` stdlib-only Python helper)
  - `.cursor/rules/50-contre-attaque.mdc`
  - `.repo-kit/contre-attaque/.gitignore` (whole state directory is gitignored)
  - `docs/contre-attaque.md`
- **Preserves:** `.repo-kit/contre-attaque/.gitignore`
- **Writes at run time:** agent-generated `open` records in `security/findings-reviewed.json`; state, evidence,
  and per-run assessment/handoff under `.repo-kit/contre-attaque/`

## cpp11

- **Description:** C++11 scaffolding, clang-format, CMake, and Cursor guidance
- **Depends:** `base`
- **Conflicts:** `typescript`, `react`, `rust`
- **Provides:**
  - `.cursor/commands/cpp11-setup.md`
  - `.cursor/skills/cpp11-standards/SKILL.md`
  - `.cursor/rules/main-rule.mdc`, `architecture.mdc`, `docs.mdc`, and `planning.mdc`
  - `.clang-format`, `CMakeLists.txt`
  - `docs/cpp11-guidelines.md`

## rust

- **Description:** Rust scaffolding, rustfmt, and Cursor guidance
- **Depends:** `base`
- **Conflicts:** `typescript`, `react`, `cpp11`
- **Provides:**
  - `.cursor/commands/rust-setup.md`
  - `.cursor/skills/rust-standards/SKILL.md`
  - `.cursor/rules/doc-and-readme.mdc`
  - `rustfmt.toml`
  - `docs/rust-guidelines.md`

## python

- **Description:** Python professional engineering standards and tooling
- **Depends:** `base`
- **Conflicts:** —
- **Provides:**
  - `.cursor/rules/python-engineering.mdc`, `sensitive-code-changes.mdc`
  - `pyproject.toml` (Ruff, Pyright, pytest defaults)

## Tools

See [tools.md](tools.md). Not modules — install with `--tool <name>`.

## Extensions

Not modules — install with `--ext <name>` on `init.sh` / `sync-cursor.sh`.
Extension deps resolve like modules (`forge` → `openspec` first).

### continue

- **Description:** Continue CLI (`cn`) project rules/prompts, Cursor dispatch rules, `AGENTS.md`, `ai-*.sh` helpers, and bashrc PATH hook
- **Provides:**
  - `.cursor/rules/continue-sidekick.mdc`, `.cursor/rules/dispatch.mdc`
  - `AGENTS.md` (cheap-tool dispatch policy at target root)
  - `.continue/rules/`, `.continue/prompts/`
  - `.repo-kit/scripts/ai-*.sh` (`ai-commit`, `ai-context`, `ai-dep`, `ai-prompter`, `ai-git-issue`)
  - `.repo-kit/.bashrc_continue` (sourced from `~/.bashrc`)
- **Host deps (prompted):** `cn`, `python3`, `grep`, `gh`, `curl`, `rg`
- **`ai-git-issue`:** drafts GitHub issues from `.repo-kit/findings/*.md` via `cn -p`, creates them with `gh`

### openspec

- **Description:** OpenSpec CLI + Cursor-oriented project init
- **Depends:** —
- **Host:** `npm i -g @fission-ai/openspec@latest`
- **Target:** `openspec init --tools cursor` when `openspec/config.yaml` is missing (re-run with `--force`)

### forge

- **Description:** [Forgekit](https://github.com/izkac/forgekit) skills + `forge` project wiring
- **Depends:** `openspec` (always installed first)
- **Host:** `npm i -g @izkac/forgekit@latest`, then `forgekit install --skills forge --agents cursor --openspec --force`
- **Target:** `forge init --cursor --openspec` when `.forge/config.json` is missing (re-run with `--force`)

### hermes

- **Description:** Local Hermes security-review workflow (rules, tasks, skills, launcher)
- **Depends:** `security` module (and thus `base`)
- **Install:** `./scripts/init.sh <target> --ext hermes` or `./scripts/sync-cursor.sh <target> --ext hermes`
- **Repository install:** selects `security` automatically. Do not pass `--security` for this path. The module copy includes `security/` and `.github/workflows/security-check.yml`. Copying that workflow does not run it, scan the tree, start a review, or change remotes.
- **Sync:** `security` and `base` are installed in full. Other modules named on the same command stay cursor-only.
- **Provides:** `.repo-kit/hermes/` (review rules, tasks, skills, `hermes-review.sh`, `reports/`)

### hermesVPS

- **Description:** VPS / upload policy prefix for the same review workflow
- **Depends:** security policy assets packaged in `extensions/hermesVPS/security-assets/` (byte copies of the canonical module files)
- **Not** an `--ext` target and not a second security module. Do not install repository files (Cursor commands, the CI workflow, or a live findings store) into the policy prefix.
- **Assessment:** `init-hermes-review` and `hermes-vps-review` do not install or sync the security module into the source checkout. A missing policy file is an error.
