# AGENTS.md

Guide for AI coding agents working in this repository. Read this first.
For people, see `README.md`.

## Golden rules (read first)

1. **Never overwrite real data or reports.** Before you run any script,
   check where it writes. If it writes anywhere under `data/` except
   `data/trading/alpaca/test/`, stop and ask the owner first.
2. **Use the test recipes for report checks.** `just test-fiscal-report`
   and `just test-balance` write to `data/trading/alpaca/test/reports/`
   and disable exchange rate lookups. Run `just test-analyze` first
   to generate the analyzed test input.
3. **Always pass explicit `--input` / `--output` / `--output-dir`
   paths** when you run a report script. The defaults point at real
   (live) data.
4. **Back up before you regenerate.** If the owner asks you to rebuild
   a real report, copy the existing files to a dated backup folder first.
5. **Never read or print secrets** (`config/`, `.env`). See "Secrets".
6. **Ask before any command that calls Alpaca or an FX provider.**
   These use real accounts and paid quotas.

Safe to run without asking: `just lint`, `just format`, `just test`,
`just test-analyze`, `just test-balance <TEST_SYMBOL>`, and
`just test-fiscal-report <YEAR>`. Report outputs stay in the test folder.
Pytest uses temporary folders for report files and may create a local cache.

## What this project is

A personal Python monorepo. It downloads trading and dividend activity
from the Alpaca brokerage API and produces **UK tax reports** for HMRC:
capital gains per UK fiscal year (6 April to 5 April) and dividend
reports, with USD to GBP conversion.

It does **not** place trades. Nothing here should ever call Alpaca
trading or order endpoints.

## Layout

```
apps/                     runnable tools (each has src/, README.md, pyproject.toml)
  fetch-trades/           Alpaca -> fills, name changes, splits (JSON)
  fetch-dividends/        Alpaca -> dividends (JSON)
  tax-report/             analysis and report generation (main business logic)
    src/analyze_events.py      merge partial fills into one event per order
    src/balance_tracker.py     per-symbol position and cost-basis report
    src/fiscal_year_report.py  capital gains per UK fiscal year, all symbols
    src/dividend_report.py     dividend report per UK fiscal year
    src/fx_utils.py            GBP conversion helper (wraps exchange_rate)
    TAX_ACCOUNTING.md          the cost-basis method used (read before
                               changing any gain calculation)
  forex/                  CLI to fetch historical exchange rates
packages/                 shared libraries
  alpaca-api/             Alpaca REST client and config loader
  exchange_rate/          FX rates from 3 providers, with a local cache
  common/                 placeholder, no code yet
config/                   local config (gitignored, see "Secrets")
data/                     inputs and outputs (mostly gitignored, see "Data")
```

## Data flow

```
fetch-trades    -> data/trading/alpaca/live/<YYYY-MM-DD>/
                     taxable_activities.json, splits.json, name_changes.json
fetch-dividends -> data/dividends/alpaca/live/<YYYY-MM-DD>/dividends.json

(manual step: copy the trade files from the dated folder up to
 data/trading/alpaca/live/ - analyze_events reads from there)

analyze_events     live/taxable_activities.json
                -> live/taxable_activities_analyzed.json
balance_tracker    analyzed file + splits      -> live/reports/<SYMBOL>...
fiscal_year_report analyzed file + splits + name changes
                -> data/tax-return/reports/
dividend_report    latest dividends.json       -> txt, json and csv reports
```

GBP conversion uses the `exchange_rate` package. Provider choice, in
order: `--fx-provider` flag, `TAX_REPORT_FX_PROVIDER` env var,
`default_provider` in `config/exchange_rates.json`, then
`exchangerate_api`. Rates are cached in `data/exchange-rates/cache.json`.

## Setup and commands

Python 3.12, PDM and `just`. PDM lives in `./venv`; always call tools
through `./venv/bin/...` or `just`.

| Task | Command |
|---|---|
| First setup | `just prepare && just install` |
| Lint | `just lint` |
| Format | `just format` |
| Tests | `just test` |
| Run on test data (safe) | `just test-analyze`, `just test-balance TEST_POS_OPEN` |
| Test fiscal report (safe) | `just test-fiscal-report 2023-24` |
| Real reports (personal data, ask first) | `just analyze`, `just fiscal-report 2025-26`, `just balance AAPL` |
| Fetch from Alpaca (real API) | `just fetch-dividends <after> <until>`, see `apps/fetch-trades/README.md` |

`just --list` shows every recipe.

## Checks before you finish a change

CI (`.github/workflows/ci.yml`) runs these; run them locally first:

1. `./venv/bin/ruff format --check apps/ packages/`
2. `./venv/bin/ruff check apps/ packages/`
3. `just test`
4. `just test-analyze`, `just test-balance TEST_POS_OPEN`, and
   `just test-fiscal-report 2023-24`

Ruff settings are in the root `pyproject.toml` (line length 100).

## Tests

- Pytest tests live in `apps/tax-report/tests/`. Use `just test` or
  `just test -k <pattern>` to select tests.
- Test data lives in `data/trading/alpaca/test/`. Each `TEST_*` symbol
  covers one scenario (open position, splits, shorts, name change, ...);
  `data/trading/alpaca/test/README.md` describes them.
- When you change calculation logic, add or update a `TEST_*` scenario
  and a test for it.
- `packages/` and the fetch apps have no tests yet.

## Secrets

- Never read, print, copy or commit files in `config/` or `.env`.
  They may hold live API keys.
- API keys come from environment variables, which override the config
  files:
  - `ALPACA_API_KEY`, `ALPACA_API_SECRET`, `ALPACA_ENVIRONMENT`,
    `ALPACA_BASE_URL`
  - `EXCHANGE_RATE_<PROVIDER>_API_KEY`, where `<PROVIDER>` is
    `APILAYER`, `OPENEXCHANGERATES` or `EXCHANGERATE_API`
- The owner injects them with 1Password: `op run --env-file=.env -- <command>`.
- Commands that call Alpaca or FX providers use real accounts and paid
  quotas. Ask before running them; prefer the test-data recipes.

## Data

- `data/trading/alpaca/test/` is tracked and safe to use.
- `data/trading/alpaca/live/`, `data/dividends/`, `data/tax-return/` and
  report folders hold the owner's real financial data. They are
  gitignored. Do not commit, upload or quote them; read them only when
  the task needs it.
- Generated files (`*_analyzed.json`, `reports/`) can be recreated; do
  not edit them by hand.

## Conventions

- Commits: Conventional Commits, see `COMMIT_CONVENTIONS.md`
  (`<type>(<scope>): <description>`, title up to 72 chars, body wrapped
  at 72). Scope is usually the app or package name, e.g. `tax-report`.
- Branches: `feat/...`, `fix/...`; open pull requests against `main`.
- New app or package: follow "Adding a New App" in `README.md`, and add
  it to `just install` and the CI install step.
