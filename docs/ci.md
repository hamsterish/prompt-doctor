# CI: `pd ci` as a merge gate

`pd ci` is prompt-doctor's read-only CI gate. It resolves a diff's changed
files (`--base-ref`/`--head-ref`, or explicit `--changed-file`), keeps only
the prompt-bearing ones, and scores those — never the whole tree, never
writing back to a scanned file.

This repo publishes a composite GitHub Action, `.github/actions/pd-ci`, so
consumers don't need to install prompt-doctor themselves. It installs
prompt-doctor from its own checkout at whatever ref you pin — no token, no
clone of your repo, no PAT.

## Two-tier posture

Run two calls to the action, not one:

- **Deterministic tier — blocks.** `deterministic-only: true`. Only the
  regex/rule-based checks run: fast, free, no LLM in the loop, no flakiness.
  Safe to let this fail the build (`advisory: false`, the default).
- **LLM-judged tier — advisory.** Full audit, `deterministic-only: false`
  (the default). This calls a judge model per file: it costs money, adds
  latency, and an outage on the judge side is a real failure mode. Set
  `advisory: true` so a bad LLM day never blocks a merge — the step still
  reports `exit-code`, `findings-file`, and `findings-count`, it just never
  fails the job. If exit-code comes back `1` (operational error — bad ref,
  judge unreachable, timeout, bad config) the step logs a `::warning::` so an
  outage never quietly reads as "clean".

## Consumer snippet — deterministic tier (blocking)

```yaml
- uses: actions/checkout@df4cb1c069e1874edd31b4311f1884172cec0e10 # v6.0.3
  with:
    fetch-depth: 0

- uses: hamsterish/prompt-doctor/.github/actions/pd-ci@v1
  with:
    base-ref: origin/main
    deterministic-only: true
    fail-on: high
```

## Consumer snippet — LLM-judged tier (advisory)

```yaml
- uses: actions/checkout@df4cb1c069e1874edd31b4311f1884172cec0e10 # v6.0.3
  with:
    fetch-depth: 0

- uses: hamsterish/prompt-doctor/.github/actions/pd-ci@v1
  with:
    base-ref: origin/main
    advisory: true
  env:
    PROMPT_DOCTOR_JUDGE__BACKEND: api
    ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
    # Point at a LiteLLM / OpenAI-compatible gateway instead of api.anthropic.com
    # if that's where your judge calls should land:
    # ANTHROPIC_BASE_URL: https://<gateway-host>
```

Want a plain block-or-don't without the `advisory` input, e.g. to fail loudly
on a judge outage instead of warning? Drop `advisory` and use the step's own
`continue-on-error: true` instead — same escape hatch, opposite failure mode
on exit 1.

## Inputs

| Input | Default | Notes |
|---|---|---|
| `base-ref` | `''` | Diff against this ref. Required unless `changed-files` is set. |
| `head-ref` | `''` | Diff up to this ref. Defaults to `HEAD`. |
| `changed-files` | `''` | Newline-delimited explicit file list. Overrides `base-ref`/`head-ref`. |
| `target-model` | `''` | Comma or newline separated. Catalog id (`sonnet-5`) or platform id (`claude-sonnet-4-5`, resolved by family and version). Default: `models.enabled`. |
| `include-kind` | `''` | Comma or newline separated. Restrict to `skill`, `prompt`, `memory`, `lesson`, `graph`. |
| `deterministic-only` | `false` | Skip the judge entirely; only rule-based checks run. |
| `jobs` | `4` | Worker concurrency. |
| `fail-on` | `high` | Minimum severity that fails the gate: `high`, `medium`, `low`, `never`. |
| `format` | `github` | `text`, `json`, or `github` (inline `::error`/`::warning` annotations). |
| `max-files` | `25` | Scan at most this many changed files. |
| `timeout-s` | `''` | Overall wall-clock budget. |
| `effort` | `''` | Override judge effort for this run. |
| `advisory` | `false` | When true, the step always succeeds — `exit-code`/`findings-file`/`findings-count` still publish. |
| `working-directory` | `.` | Directory to run `pd ci` in. |
| `python-version` | `3.12` | Python version for the prompt-doctor install. |

## Outputs

| Output | Meaning |
|---|---|
| `exit-code` | pd's real exit code (see below). |
| `findings-file` | Path to the JSON report — only set when `format: json`. |
| `findings-count` | Total finding count for the run. |

## Exit-code contract

| Code | Meaning |
|---|---|
| `0` | Clean. No finding at or above `--fail-on`. |
| `2` | At least one finding at or above `--fail-on`. |
| `1` | Operational error — bad ref, judge unreachable, timeout, bad config. Not a verdict on the prompt; the scan didn't complete. |

`--fail-on never` can still exit `1` — turning off the severity gate doesn't
turn off the "did the scan even run" check.

On an exceeded `--timeout-s`, an in-flight `claude-cli`-backend judge call is
killed outright (the same subprocess-kill path the FastAPI server's stop
button uses) so the gate returns promptly instead of blocking for the rest
of that call; an `api`-backend call has no subprocess to kill, so it's
bounded only by its own request timeout, not by an active cancellation.

## Pointing the judge at an LLM in CI

A pipeline runner has no interactive `claude` login, so the default
`judge.backend: claude-cli` won't work unattended. Switch to the API backend:

```
PROMPT_DOCTOR_JUDGE__BACKEND=api
ANTHROPIC_API_KEY=...          # or PROMPT_DOCTOR_ANTHROPIC_API_KEY
ANTHROPIC_BASE_URL=...         # or PROMPT_DOCTOR_ANTHROPIC_BASE_URL, optional
```

The bare `ANTHROPIC_API_KEY`/`ANTHROPIC_BASE_URL` env vars are picked up
automatically if the prefixed settings aren't already set. `judge.backend:
api` needs a concrete model id, not a CLI alias like `sonnet`; if the target
is a gateway whose model names don't match Anthropic's own ids, map them with
`PROMPT_DOCTOR_JUDGE__API_MODELS__<ALIAS>=<gateway-model-id>` (or
`judge.api_models` in `~/.prompt-doctor/config.yaml`).

## Referencing `@v1`

The `@v1` ref in the snippets above only resolves once a `v1` tag exists. No
tags are cut yet, so until one is, pin a commit SHA directly instead of `@v1`.

The local-path reference used in this repo's own dogfood job
(`./.github/actions/pd-ci`) works today regardless — it's resolved from the
same checkout, not fetched cross-repo.
