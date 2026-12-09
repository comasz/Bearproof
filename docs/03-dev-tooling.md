# Dev tooling

> Part of Bearproof, licensed under Apache-2.0.

One task runner holds every command a developer needs, so nobody has to remember ad hoc shell commands, and nothing in the toolchain can place a live trade.

## Task runner

Use [Task](https://taskfile.dev) (go-task) with a single `Taskfile.yml` at the repo root. Every public task has a one-line `desc`, so `task --list` documents it. Helper tasks are marked internal.

**Tasks to create:**

| Task | What it does | Notes |
| --- | --- | --- |
| `setup` | Install dependencies, create the local `.env` from `.env.example` if missing | Never prints key values |
| `test` | Run all tests | Uses synthetic fixtures only |
| `lint` | Linting and type checks | |
| `format` | Auto-format the code | |
| `check-secrets` | Run [gitleaks](https://github.com/gitleaks/gitleaks) over the full git history and uncommitted changes, then the project's own key patterns | Fails on any finding; never prints values. CI also runs gitleaks on every push in a separate Secret scan workflow |
| `check-licences` | List dependency licences and fail on any not compatible with Apache-2.0 | |
| `check-data` | Fail if data files, databases, logs or exports are tracked by git | |
| `fetch-data` | Run every collector once, writing to the local database | Respects rate limits |
| `score-now` | Recalculate the risk score from stored data and print a plain summary | Read only |
| `dashboard` | Start the web dashboard locally | |
| `backtest` | Run the backtester over a given date range | Needs a longer timeout |
| `paper-run` | Run the bot against the paper broker adapter for one cycle | Paper only, by design |
| `tax-export-sample` | Produce a tax export from synthetic test trades | Never real data |

**What `fetch-data` does today:** it reads your holdings, fetches a price for each one (Finnhub for US stocks when `BEARPROOF_FINNHUB_API_KEY` is set, Stooq for the rest), then fetches the official NBP exchange rates, and prints a short plain-language report. Keys are read from your `.env` file and are never printed. Each provider has its own request limit from `settings.toml`. A provider that is blocked or rejects the key is reported once, and the last good prices stay in place, marked out of date. The exit code is 0 when the run finished (even with provider problems, which are in the report) and 1 when it could not run or a step failed unexpectedly. Collectors for later phases are added to the same task as they are built.

**Tasks that must never exist:** anything that places, modifies or cancels live orders; anything that prints secrets or the `.env` file; anything that publishes data, scores or signals anywhere.

## Read-only MCP server for the dashboard (later phase)

After dashboard phase 6, add an optional local MCP server so the owner can ask an AI assistant questions such as "what is my risk score and why?".

- Off by default; local stdio transport only; never exposed to the network.
- Read-only tools only: current score and band, band history, holdings summary with risk labels and stop levels, latest briefing with sources, recent alerts.
- No tools that write, trade, change settings or reveal keys or account numbers.
- Every call is logged.

## Continuous integration

Run on every pull request: `test`, `lint`, `check-secrets`, `check-licences` and `check-data`. In the GitHub repository settings, also turn on secret scanning with push protection and Dependabot alerts.
