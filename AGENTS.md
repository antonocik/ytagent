# AGENTS.md

Repository-specific notes for coding agents.

## What this is

`ytagent` is a Python CLI + tool-calling agent that manages one or more YouTube channels the
user owns: recurring content calendar, metadata drafting, scheduled uploads, metadata edits,
cross-channel re-uploads from a local master file, and Shorts clip plans.

## Commands

```bash
python -m pytest -q
python -m ruff check ytagent tests --select F,E,W,I --line-length 110
python -m ruff format ytagent tests --line-length 110
python -m ytagent --help
```

The console script installs to `~/.local/bin` which is not on `PATH` in this image; use
`python -m ytagent` instead.

## Architecture

- `ytagent/db.py` — SQLite (`slots`, `audit`, `quota`). Slot status machine:
  `planned → drafted → uploading → scheduled → published`, plus `failed`.
- `ytagent/youtube.py` — `YouTubeClient` wraps Data API v3. `assert_owned()` is the security
  boundary: every write re-fetches the video and compares `snippet.channelId` to the
  authenticated channel. Never bypass it.
- `ytagent/planner.py` — calendar generation + metadata drafting. `fallback_draft()` must keep
  working without an LLM so the CLI is usable offline.
- `ytagent/scheduler.py` — one `tick()` = draft due slots, upload attached files, verify
  published. Upload failure is terminal (`failed`) to avoid double uploads; recovery is
  `ytagent retry <id>`.
- `ytagent/repurpose.py` — metadata rewrite, duplicate, Shorts plan (ffmpeg command strings
  only; it does not execute them).
- `ytagent/skills.py` — loads `.agents/skills/yt-*/SKILL.md` playbooks, runs their stdlib
  tools through `SkillLibrary`, and exposes them as agent tools. `templates/voice.md` is copied
  to `data/voice.md` by `ytagent voice --init`.
- `ytagent/mimic.py` — owned/licensed video → frame analysis (vision LLM) → scene brief →
  prompt → generated variations. `check_rights()` is the compliance gate; `DryRunGenerator`
  keeps the flow usable without a paid video API.
- `ytagent/tools.py` — tool registry used by both the agent and the CLI-adjacent paths.
  Handlers return JSON-serialisable dicts; exceptions are converted to `{"error": ...}`.
- `ytagent/agent.py` — OpenAI-compatible tool-calling loop.

## Testing conventions

- All tests are offline. `tests/fakes.py` provides `FakeBackend`/`FakeService`/`FakeClient`
  for the YouTube API and `ScriptedLLM` for chat replies.
- `FakeBackend._update` models the real API's part-replacement semantics: fields omitted from
  a `status` update (e.g. `publishAt`) are cleared.
- When adding a tool, add a handler test in `tests/test_agent.py` and a CLI test in
  `tests/test_cli.py` when it has a CLI surface.

## Gotchas

- The YouTube Data API cannot download videos. Duplication always needs a local master file.
- Upload costs 1600 quota units; `Store.add_quota` is approximate and shared with other tools.
- `publishAt` must be timezone-aware and in the future; scheduling forces `privacyStatus=private`.
- `update_metadata` sends the full snippet, because `videos.update` replaces the requested part.
- Account names are restricted to `[A-Za-z0-9_-]` to keep token paths inside `tokens/`.
- `mimic` never downloads third-party video and never copies frames/audio. It requires either
  `--video-id` (ownership verified via the API) or an explicit `--rights own|licensed`
  attestation, with `--license-ref` mandatory for licensed footage.
- Frame extraction shells out to ffmpeg from `imageio-ffmpeg` (or `ffmpeg` on PATH); tests that
  need it skip when no binary is available.
- Skill tools are local stdlib scripts run with `subprocess` (list args, no shell) and `--json`.
  They never touch the network; keep it that way when adding skills.
- Planner prompts include a truncated playbook and the voice profile; title lint must never block
  a draft (it is wrapped in a broad except on purpose).
- The Replicate adapter is the only video provider wired up; add another by implementing
  `VideoGenerator` and extending `build_generator`.
- `.env`, `tokens/`, and `client_secret*.json` are git-ignored; never commit them.
