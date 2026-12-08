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
python -m ytagent serve --host 127.0.0.1 --port 8000   # Studio UI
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
- `ytagent/export.py` — `build_archive()` zips the project into `ytagent-studio/` and must
  skip `.env`, `client_secret.json`, `tokens/`, `data/`, `.git`, caches and `*.sqlite3`.
  `/api/download` and `ytagent export` both call it.
- `ytagent/agent.py` — OpenAI-compatible tool-calling loop; `run(message, trace=[...])`
  records tool calls for the web UI.
- `ytagent/runtime.py` — shared `build_planner` / `build_scheduler` / `run_mimic` /
  `build_extra_tools`. CLI and web both use it; keep them in sync through this module.
- `ytagent/web.py` — `create_app(settings, client_factory=..., env_file=...)` FastAPI
  factory. One `Store` per request (sqlite connections are not thread-safe). `static/` is
  plain HTML/CSS/JS with no build step; API errors surface as `{"detail": ...}`.
  Live settings live in `app.state.settings`; `POST /api/settings/llm` rewrites `.env` and
  swaps that object, so never capture the `settings` argument in request closures.
  OAuth flows are kept in `app.state.oauth_flows` (in-memory, single process).
  Desktop (`installed`) clients on a remote host use the loopback redirect
  `http://localhost:8000/api/auth/callback`; users finish with
  `POST /api/auth/exchange` (paste the redirected URL) when the browser cannot reach
  loopback. `_normalize_public_url()` strips paths and rejects youtube.com/google.com
  hosts so a pasted channel URL cannot break the redirect. `_normalize_client_secret()`
  accepts the full downloaded file, a flat `{client_id, client_secret}` object, or an
  `installed`/`web` wrapper, and fills `auth_uri`/`token_uri` defaults before saving.
  Successful LLM tests write `data/llm_verified.json`; saving settings or a failed test
  deletes it, and `/api/config` exposes `llm_verified` so the UI never claims a key works
  without evidence.
  `_public_base()` builds the OAuth redirect from `YTAGENT_PUBLIC_URL`, then
  `X-Forwarded-Proto/Host`, then `request.base_url`; keep that order so the URI registered
  in Google Cloud actually matches.

## Testing conventions

- All tests are offline. `tests/fakes.py` provides `FakeBackend`/`FakeService`/`FakeClient`
  for the YouTube API and `ScriptedLLM` for chat replies.
- `FakeBackend._update` models the real API's part-replacement semantics: fields omitted from
  a `status` update (e.g. `publishAt`) are cleared.
- When adding a tool, add a handler test in `tests/test_agent.py` and a CLI test in
  `tests/test_cli.py` when it has a CLI surface.

## Gotchas

- Channel metadata fetched by `/api/channel` is cached in `data/channels/<account>.json`
  (0600) and served from `/api/config` so the header can show the logged-in channel
  without spending quota. `DELETE /api/auth/accounts/<account>` removes the token and the
  cache entry.
- `ytagent/public_api.py` provides read-only YouTube access with an API key
  (`YTAGENT_YOUTUBE_API_KEY`). API keys cannot upload or edit; those paths stay on
  OAuth. `/api/youtube/api-key` verifies and stores the key, and
  `/api/youtube/public/channel` resolves a channel and lists its recent uploads.
- `Store` opens sqlite with `check_same_thread=False`: FastAPI may close the per-request
  store from a different threadpool worker than the one that opened it.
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
- The Studio UI has no authentication. `serve` binds `127.0.0.1` by default; do not expose
  it publicly without an authenticating reverse proxy.
- `/api/download` is built on demand from the working tree. Keep `EXCLUDED_DIRS` /
  `EXCLUDED_NAMES` current whenever a new secret or data path is added.
- LLM errors are rewritten by `_friendly_llm_error()` (401/403, 404, 429 quota vs rate
  limit, connection). `LLM` raises with the provider's response body so quota errors are
  distinguishable; never log or return the key.
- `/api/settings` must never return `llm_api_key` or client secrets. `_write_env` only
  replaces known keys and writes mode `0600`; tests pass `env_file` so they never touch the
  real `.env`.
- Web tests inject `client_factory` so no OAuth token is needed; `/api/videos` without a
  token must stay a 401, not a 500 (client construction is inside the try block).
- Planner prompts include a truncated playbook and the voice profile; title lint must never block
  a draft (it is wrapped in a broad except on purpose).
- The Replicate adapter is the only video provider wired up; add another by implementing
  `VideoGenerator` and extending `build_generator`.
- `.env`, `tokens/`, and `client_secret*.json` are git-ignored; never commit them.
