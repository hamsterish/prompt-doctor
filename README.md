# Prompt Doctor

Local reviewer for skills, prompts, and memories. It scores them against the models this machine actually uses, then waits for a human to apply, skip, or undo. Nothing on disk is rewritten until Apply.

This is a local-first tool: it scores the prompt files on your own machine, under `~/.claude` and `~/.cursor` by default. The same read-only audit loop also runs as a CI gate (see below).

## Architecture

```
scan disk  →  SQLite catalog
ingest     →  rule pack (vendor docs + house rules)
claude -p  →  scores + findings  (sonnet; opus on flagged files)
UI / CLI   →  you apply, skip, undo, or measure before vs after
```

Scan walks `~/.claude` and `~/.cursor` by default. Add extra folders from the CLI or the Scan spots table, and tick which kinds each folder should contribute. State lives in `~/.prompt-doctor/` (SQLite, config, packs, file backups). Files already scored for the current pack are skipped while pending, snoozed, or skipped findings remain. If that list is clear, a new audit scores every file in the folders.

The judge is the logged-in Claude Code CLI (`claude -p`), not an API key. The rule pack goes in the system prompt so Claude Code can cache it across files.

## Tech stack

Python 3.12, FastAPI, SQLite, Typer, uv. HTML/JS UI, no frontend build.

## Install

Needs Python 3.12+, [uv](https://docs.astral.sh/uv/), and a logged-in `claude`.

```bash
git clone git@github.com:hamsterish/prompt-doctor.git
cd prompt-doctor
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"
```

If audit later says you are not logged in, run `claude` once and finish `/login`.

First run:

```bash
prompt-doctor ingest --offline
prompt-doctor scan
prompt-doctor serve
```

Open http://127.0.0.1:8787, tick the models this machine uses, then Run audit. Same from the CLI: `prompt-doctor audit`.

`ingest --offline` uses the rules shipped in git. Drop `--offline` when you want it to refetch vendor docs and recompile.

The sources are in `prompt_doctor/rules/sources.yaml`. Anthropic's guides are fetched as markdown, anything else is stripped to its visible text. Each source in the pack is marked `ok`, `truncated` (only part of it was read) or `failed`.

## Models

The catalog is in `prompt_doctor/models.py`. A fresh config scores against the current generation; older models stay in the list so you can tick them. Platform ids resolve by family and version, so `claude-opus-5-5` is scored as `opus-5.5` and `claude-opus-5` as `opus-5`.

`compare` runs a catalog model by its full id. `bench` takes whatever name you give it, and short names like `sonnet` move to each new release. Both save the model that actually answered with every sample.

`judge.backend: api` still uses the Claude 5 models: it forces the tool call, which Opus 5.5 and Sonnet 5.5 reject.

Optional Sunday 09:00 job on macOS (ingest + scan + audit):

```bash
prompt-doctor install-schedule
```

## Config

Settings, the SQLite catalog, rule packs, and apply backups live under `~/.prompt-doctor/`. Scan roots are in:

```
~/.prompt-doctor/config.yaml
```

Override the path with `PROMPT_DOCTOR_CONFIG=/path/to/config.yaml`. First run writes a default file if none exists.

Scan defaults to `~/.claude` and `~/.cursor`, every artefact kind on. Same shape as the Scan spots table:

```yaml
scan:
  spots:
    - path: ~/.claude
      kinds: [skill, prompt, memory, lesson]
    - path: ~/.cursor
      kinds: [skill, prompt, memory, lesson]
```

Edit that yaml, or use the CLI (the UI writes the same keys):

```bash
prompt-doctor spots
prompt-doctor spots add ~/Code --kinds skill,prompt
prompt-doctor spots kinds ~/.claude skill,memory,lesson
prompt-doctor spots remove ~/Code
prompt-doctor spots reset          # back to ~/.claude and ~/.cursor
prompt-doctor scope add ~/Code/one-repo
prompt-doctor scope clear
prompt-doctor scan
```

`kinds` is a comma-separated list of `skill`, `prompt`, `memory`, `lesson`. `none` keeps the folder in the list but contributes nothing. `scan.scope` is a temporary limit; empty means every spot. Older `scan.skills` / `scan.prompts` / `scan.memories` / `scan.projects` lists still work if `scan.spots` is absent.

## Commands

| Command | What it does |
|---|---|
| `prompt-doctor ingest [--offline]` | Compile the rule pack |
| `prompt-doctor scan` | Catalog local skills, prompts, memories, lessons |
| `prompt-doctor spots` | List scan folders |
| `prompt-doctor spots add PATH [--kinds …]` | Add a scan folder |
| `prompt-doctor spots kinds PATH KINDS` | Set kinds on a folder |
| `prompt-doctor spots remove PATH` | Drop a scan folder |
| `prompt-doctor spots reset` | Restore `~/.claude` and `~/.cursor` |
| `prompt-doctor scope add PATH` | Limit later scans to this folder |
| `prompt-doctor scope clear` | Scan every spot again |
| `prompt-doctor audit [--force]` | Score the catalog. `--force` re-scores files already done for this pack |
| `prompt-doctor serve [--port]` | Review UI |
| `prompt-doctor bench --arm baseline` | Measure before apply (`--arm before` is the same) |
| `prompt-doctor bench --arm after` | Measure after apply |
| `prompt-doctor bench --resume` | Continue a paused measurement |
| `prompt-doctor bench --show` | Print the latest table without calling Claude |
| `prompt-doctor bench --cwd PATH --repeats N` | Set the project folder and measured-run count |
| `prompt-doctor topics` | Draft questions from local CLAUDE.md, skills, and memory |
| `prompt-doctor status` | Catalog and inbox counts |
| `prompt-doctor install-schedule` | macOS launchd weekly job |

Do not run an audit, a benchmark, and topic generation at the same time. They all use `claude`.

## Benchmark

Same questions, real project folder, before vs after a batch of Applies. Claude Code loads CLAUDE.md, skills, and memory from that folder. Warmup is discarded; the table is the median of the measured runs. No word cap. Writes are blocked.

Default folder is the current working directory. Point it at the project you actually work in:

```bash
prompt-doctor bench --cwd /path/to/project --repeats 3 --show
prompt-doctor bench --arm baseline
# apply a batch in the UI, or leave the files as they are
prompt-doctor bench --arm after
prompt-doctor bench --show
```

`prompt-doctor topics` proposes 4–6 questions from local files. It does not wait for a Review scan; if a scan already ran it uses that catalog. Thin corpora keep the shipped starter questions.

Interested in benchmarking? I tested a cleaned-up CLAUDE.md against the original on real jobs, with a small and a big model, and wrote it up: [Do cleverer models need less telling? I tested it on my own website](https://hamid-afshar.com/blog/prompt-doctor-before-and-after/). That test ran whole jobs rather than using `bench`.

## Develop

```bash
source .venv/bin/activate
uv run pytest
uv run prompt-doctor serve
```

Restart serve after Python changes. `prompt_doctor/web/` is static; if the browser keeps an old `app.js` / `styles.css`, bump the `?v=` query in `index.html`.

## CI

`pd ci` is a separate, read-only gate meant for pipelines, not the interactive laptop workflow above — see [docs/ci.md](docs/ci.md) for the consumer GitHub Action, the two-tier (deterministic-blocks / LLM-advisory) posture, inputs/outputs, and the exit-code contract.

## Logs

There is no log file. Serve writes to the terminal you started it in.

Most of what you see is uvicorn access lines (`GET /api/jobs/... 200`). That is the UI polling, not actual work. Audit prints a line when it scores, pauses, or fails a file. Bench CLI prints progress on stderr and the table on stdout. With only the UI running:

```bash
curl -s "http://127.0.0.1:8787/api/jobs?status=running"
```

Look at `detail.current`, `detail.done`, and `detail.total`. Claude's own output is captured by the subprocess and not streamed here.

## Update

```bash
cd prompt-doctor
git pull
source .venv/bin/activate
uv pip install -e ".[dev]"
```

Restart serve if it was running.

Pulling code does not re-score files by itself. After a pull that shipped new rules, or when you want a fresh vendor compile:

```bash
prompt-doctor ingest --offline    # omit --offline to refetch vendor pages
prompt-doctor scan
prompt-doctor audit               # or Run audit in the UI
```

A new pack id re-scores everything. If pending, snoozed, or skipped findings remain for this pack, already-scored files stay skipped even if they changed. If that list is clear, Run audit scores every file in the folders. `prompt-doctor audit --force` re-scores the lot. Re-score this file in the UI does one path. Resume continues without restarting already-scored files.

Applied findings stay applied. Tick Show applied in the inbox if you want them back.
