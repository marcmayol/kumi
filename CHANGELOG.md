# Changelog

## Unreleased

- `kumi recepcion` no longer re-decides where a task goes on every pass: a page can say it (`Kumi: oficina` or `Kumi: <repo>`), and otherwise the first decision is remembered. A task that comes back every day (a post with a date) always goes to the same place. The classifier is also told that publishing a post is not a code change.

- Human PRs explain themselves in plain words, readable on a phone: what was asked, what Kumi did, which files change, how the tests went, why it needs you and what each answer does. The title is the task, not «PR humana».
- A task whose factory changes nothing ends as `sin_cambios` with a normal notice: no tests, no PR, no publishing, and its worktree and branch are removed.

- `app` channel: the `vista` answer (seen in the app) is marked as collected instead of retried forever, and a channel with no `base` or key stays off without reporting failures.

- Fixed: the publishing recipe that Kumi detects and saves as TOML wrote `code = null` for projects with a version but no version code (Cargo, npm…). TOML has no null, so the recipe could not be read back and the task failed when publishing. Keys without a value are now left out. First unit tests, in `pruebas/` (`uv run python -m unittest discover -s pruebas`).
- New `app` channel: your own phone app talks to Kumi through a webhook API (e.g. an n8n flow), outgoing requests only. Human PRs, questions and finished tasks are sent to `POST /eventos` with project, branch, risk and the diff; answers are read from `GET /respuestas` on every `kumi recepcion` pass (or `kumi app`) and marked with `POST /respuestas/recogida` only once applied, so a failure is retried. An empty response counts as an error.
- `abrir_pr = true` on a channel: on a human PR, Kumi pushes the branch and opens (or reuses) its GitHub PR so the code can be read on the phone, and closes it when the task ships or is dropped.
- New message type `terminada` for shipped tasks (falls back to the `aviso` channels).
- `kumi descartar <id> [reason]`: closes a task without shipping or relaunching anything (decision closed, worktree removed, Notion page set to «Listo»).
- Secrets can live in a file outside the repo: `<key>_archivo` next to `<key>_env`.
- Tasks that come from Notion remember their page, and their child tasks inherit it.
- Tasks that the office (oficina) does on its own, with no repo, now notify too: `terminada` when they end «Listo», `aviso` otherwise. Before, they reached no channel, so they never showed up in the app.

## 0.3.0 (2026-11-12)

- Traces: each task is an OpenTelemetry trace (task → steps → what each agent does). Every agent gets `TRACEPARENT`; Claude Code hangs its model calls, tools and subagents under the step that launched it. Child tasks stay in their parent's trace. With `[trazas] endpoint`, Kumi sends its spans over OTLP/HTTP (no new dependencies) and turns on Claude Code's telemetry towards the same receiver.
- Time cap per agent: `[recursos] tope_agente_min` (240 by default, 0 = no cap). An agent that hangs used to block its task forever; now, when it passes the cap, Kumi kills it together with everything it launched (builds, emulators, subagents), notes it in `salida.jsonl` and the step falls back to the next engine or fails. The longest real run seen so far was 57 min.
- Turn count fixed: a Claude Code session can emit several `result` events (when background tasks wake it up). The cost is cumulative, but turns are per stretch: they were taken from the last one only (35 instead of 154 in a real Android run). Now they are added up.

## 0.2.0 (2026-11-09)

- Everything runs in parallel: `kumi recepcion` launches every task and idea that is due, each in its own process, up to `[recursos] max_paralelo`, and returns at once; the next pass knows which ones are still running.
- The test chains of a task run at the same time (each one still waits for its slot, e.g. a single emulator).
- Before starting an agent or launching a task, Kumi checks free disk and RAM (`[recursos] min_disco_gb`, `min_sistema_gb`, `min_ram_gb`) and waits until there is room.
- `kumi recepcion` logs the tasks it skips because of the `humano` field, once per edit, with the reason.

## 0.1.0 (2026-11-09)

First public release.

- Installable package: `uv tool install git+https://github.com/marcmayol/kumi`, command `kumi`.
- `kumi init` creates `~/.kumi` with a minimal `kumi.toml` and reports missing engines.
- Working data (tasks, worktrees, registry, your own chains) lives in `~/.kumi` (`KUMI_HOME`), apart from the built-in catalog.
- Spend caps per task and per day (`[gasto]`), `kumi gasto`.
- Any engine and model per role, with fallback: Claude Code, Codex CLI, Gemini CLI, OpenCode, Aider, or your own command.
- Two-way channels: desktop, Telegram, Discord, ntfy, email, Notion (`kumi recepcion`).
- Risk computed by code right after the factory; human approval last, with everything green.
- Catalog: Android, web, Rust, Python, Alexa, Node desktop, Claude Code plugins, SEO/GEO, plus cyber, desktop and review test chains.
