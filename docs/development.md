# Development guide

How Bearproof is built, and the rules every change must follow. Read it before writing code or opening a pull request.

## Read first, in this order

1. [README.md](../README.md) for what the project is.
2. [legal-and-compliance.md](legal-and-compliance.md). Its rules override anything else when they conflict.
3. [01-dashboard-spec.md](01-dashboard-spec.md), then [02-trading-bot-spec.md](02-trading-bot-spec.md).
4. [03-dev-tooling.md](03-dev-tooling.md) and [04-design-reference.md](04-design-reference.md).

## Build order

1. Dashboard phases 1 to 7, in the order given in the dashboard spec.
2. Only then the trading bot, phases 1 to 8, starting with the paper broker adapter.
3. Each phase ends with passing tests and a short summary of what changed, so the owner can check it.

## Rules that are never broken

- **No live trading without the approval flow.** No code path, script, task or MCP tool may place, modify or cancel a live order except through the Telegram approval flow in the bot spec. Never add a task runner task or MCP tool that trades.
- **No secrets in the repo.** Read keys only from environment variables or a secrets store. Never print, log or commit them. Never commit `.env`.
- **No data in the repo.** Never commit downloaded market data, filings, Congress records, news text, caches, databases, logs or exports. Tests use small synthetic fixtures written by hand.
- **No personal data.** Never add real holdings, account numbers, chat IDs, names or addresses to code, tests, docs, examples or commit messages. Use made-up tickers such as ABC and DEF.
- **No broadcasting.** Telegram output goes only to the single configured owner chat. Do not build group, channel, social media, email list or public web page outputs for signals, scores or proposals.
- **Congress module off by default.** When switched on, show the personal-use notice described in the legal doc.
- **Respect data provider rules.** Rate-limit every connector. For SEC EDGAR, send the owner's declared name and email in the User-Agent and stay at or below 10 requests a second. Never scrape sites whose terms forbid it.
- **News:** store headlines, short summaries and links only, never full article text.
- **AI never decides.** AI output may explain and adjust the score by at most 5 points with sources. It never creates orders by itself.
- **Licences of other code.** Only add dependencies under licences compatible with Apache-2.0 (for example MIT, BSD, ISC, Apache-2.0, MPL-2.0). Do not add GPL or AGPL libraries to the application. Never copy code, styles or assets from other projects unless their licence allows it and the notice is added to NOTICE.
- **Settings, not constants.** Every threshold, weight, cap and schedule lives in a settings file with documented defaults.

## Conventions

- Back end in Python with type hints, tests for every rule, and clear module boundaries: connectors, risk engine, AI analyst, alerts, web, bot.
- Every user-facing number shows its "as of" time, and every jargon term uses the shared glossary.
- Write plain-language messages for errors and alerts. The audience is a private investor, not a developer.
- Use the task runner commands in [03-dev-tooling.md](03-dev-tooling.md) rather than ad hoc shell commands.
