# Bearproof

A self-hosted market risk dashboard and an approval-first trading assistant for private investors. It scores how risky the market is from 0 to 100 using fixed, transparent rules, explains why in plain language, suggests protective stop levels for your holdings, and alerts you on Telegram. An optional bot turns those rules into exact order proposals that are only placed after you tap Approve.

**This is software, not financial, investment or tax advice.** Read [DISCLAIMER.md](DISCLAIMER.md) before using it with real money.

## Status

Early development. The project tooling, CI checks and settings loader are in place, and work on dashboard phase 1 (the skeleton) is under way. Nothing is usable yet. The docs in [`docs/`](docs/) describe the full system, and the [development guide](docs/development.md) sets the build order and the rules every change must follow.

## What it does

- **Risk score.** A rules-based score from 0 to 100 across 13 indicator groups (trend, volatility, options, big investors, positioning, breadth, credit, liquidity, economy, sentiment, safe havens, Congress, history), shown as a band: Calm, Watch, Elevated, High, Extreme.
- **Holdings view.** Every holding with its value in your base currency, a risk label with a plain reason, and a suggested stop level recalculated after each close.
- **AI briefing.** Four times each trading day an AI model summarises relevant news and filings, with a link for every claim. It can nudge the score by at most 5 points and never decides anything on its own.
- **Alerts.** Telegram messages to your private chat only, with quiet hours and a daily cap.
- **Trading bot (optional).** Drafts orders from written rules, runs pre-trade checks, and waits for your approval on every single order. Paper trading first; live trading is off by default.
- **Tax records.** Poland (PLN, PIT-38) is the first tax profile. Informational only.

## What it is not

- Not a signal service. It never publishes or broadcasts signals, scores or trade ideas.
- Not a hosted service. Each person runs their own copy for their own money.
- Not a price predictor, and not expected to beat the market. Its job is discipline and limiting large losses.

## Safety by design

- Every order needs the owner's explicit approval, and hard caps hold even after approval.
- No margin, leverage, short selling, options or CFDs.
- Rules decide; the AI explains. A failing or missing AI leaves a fully working rule-based system.
- Live trading needs both a settings switch and a Telegram confirmation, and only after backtest and paper-trading gates are passed.

## Bring your own keys

Every user registers their own free accounts and keys (Finnhub, FRED, OpenAI, Telegram, and a broker if using the bot). Keys go in a local `.env` file, copied from [`.env.example`](.env.example), which git ignores. The repo never contains market data, and you must follow each provider's terms.

## Documentation

| Doc | What it covers |
| --- | --- |
| [Development guide](docs/development.md) | Build order, rules that are never broken, code conventions |
| [01 Dashboard spec](docs/01-dashboard-spec.md) | Screens, holdings, risk model, data sources, AI checks, alerts, build phases |
| [02 Trading bot spec](docs/02-trading-bot-spec.md) | Rules, order handling, brokers, safety limits, backtesting, tax records |
| [03 Dev tooling](docs/03-dev-tooling.md) | Task runner, optional read-only MCP server, CI checks |
| [04 Design reference](docs/04-design-reference.md) | Desktop and mobile layout |
| [Legal and compliance](docs/legal-and-compliance.md) | Licences, data terms, signals, Congress data, AI provider rules |

## Contributing

Contributions are welcome under the terms in [CONTRIBUTING.md](CONTRIBUTING.md), including the Developer Certificate of Origin sign-off. Please also read the [Code of Conduct](CODE_OF_CONDUCT.md). Security problems go through [SECURITY.md](SECURITY.md), not public issues.

## License

Licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE).

Names of brokers, data providers, AI providers, indices and messaging apps are used only to describe compatibility. They are trademarks of their owners, and this project is not affiliated with or endorsed by any of them.
