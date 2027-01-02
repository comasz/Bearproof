# Legal and compliance

> These are the project's design rules for staying on the right side of licences, data terms and financial rules. They are not legal advice, and the maintainers are not lawyers. Anyone planning commercial use, a hosted service or public signals should get their own legal advice first.

Bearproof is built for one situation: a person self-hosts their own copy and uses it only for their own money. Every rule below keeps it in that situation.

## Project licence

- The project is licensed under Apache-2.0. Contributions are accepted under the same licence, with a Developer Certificate of Origin sign-off (see [CONTRIBUTING.md](../CONTRIBUTING.md)).
- Apache-2.0's patent clause means each contributor grants users a licence to any of their patents that the contributed code uses. Nobody needs to file patents.
- Dependencies must use licences compatible with Apache-2.0 (for example MIT, BSD, ISC, Apache-2.0, MPL-2.0). GPL and AGPL libraries are not added to the application. CI checks dependency licences.

## Other projects used or referenced

| Project | Licence | How it is used |
| --- | --- | --- |
| Admin-dashboard layouts in general | n/a | The desktop layout in [04-design-reference.md](04-design-reference.md) is a common pattern, described in our own words. No code, styles, images or text are copied from any other project |

## Signals are never published

Under the EU Market Abuse Regulation, [an investment recommendation can be any post, video or other public communication giving advice or ideas about buying or selling a financial instrument](https://www.esma.europa.eu/node/207211). Publishing one triggers duties to present it objectively and disclose conflicts of interest, with fines for getting it wrong.

Design rules:

- Alerts, scores, briefings and proposals go only to the owner's single private Telegram chat and the owner's logged-in dashboard.
- No group chats, public channels, social media posting, email lists or public pages for any of them.
- Pull requests adding broadcast features are declined.

## Other people's money

The tool trades only the owner's own account. Using it to manage anyone else's money, or selling access to its proposals, may need authorisation from a financial regulator (in Poland, the KNF). The project offers no features for multiple clients, pooled accounts or subscriptions.

## Congress disclosure data

The House disclosure site states that it is [unlawful to use the information in these reports for any commercial purpose, other than by news and communications media for dissemination to the general public](https://disclosures-clerk.house.gov/FinancialDisclosure/ViewSearch), among other restrictions.

Design rules:

- The Congress module is off by default.
- Switching it on shows a notice: personal, non-commercial use only.
- Parsed Congress data is never published, exported for sharing or included in the repo.
- Forks offering paid products should remove this module or get legal advice.

## Market data terms

- Each user registers their own keys and accepts each provider's terms. Free plans are usually personal licences; for example, Finnhub's free tier is non-commercial, and [a monetised app or one that redistributes data needs a paid plan](https://apicostcalc.com/finnhub.html).
- No market data, caches, database dumps or exports are ever committed. Tests use hand-written synthetic data.
- No public demo with live data.
- Some FRED series belong to third parties. The high-yield spread is ICE BofA data, and FRED notes that [such data is copyrighted and its terms should be checked before sharing](https://fred.stlouisfed.org/graph/?g=1lax). Keep it inside the private dashboard; never in screenshots, docs or sample files.
- The S&P 500 index series that feeds the market trend indicators (FRED series SP500) is S&P Dow Jones Indices data. FRED carries only about the last ten years of it for that reason. It is read through the owner's own FRED key, kept inside the private dashboard and handled like the other third-party FRED series: never in screenshots, docs or sample files. Only the derived figures (distance from the averages, drop from the high) are shown.
- Alpha Vantage: its [terms of service](https://www.alphavantage.co/terms_of_service/) grant the free key for personal, non-commercial use (investment analysis, research, testing and monitoring that are private and individual). Use counts as commercial if the data is provided to anyone else, if it is used for a company or other organisation, or if the user works for a financial adviser, broker, bank or similar firm; those users need a paid plan agreed with Alpha Vantage. Each user registers their own key, the free key is reported to allow 25 requests a day (the request limits are settings, the daily one counted over the last 24 hours), and the connector never goes past them. Prices stay inside the private dashboard and are never put in screenshots, docs, sample files or any public page. The terms do not say anything about keeping a local copy of the answers, which are stored only as the private raw copy of each request (without the key).
- Warsaw Stock Exchange (GPW): the daily price archive page offers a free download of each session's delayed prices. Bearproof uses it only for the owner's private, single-user dashboard: at most one download per trading day, made after that session has closed; the day's figures are kept on the machine and a day already kept is never downloaded again; a plain User-Agent that names the program and carries no personal details; the site's `robots.txt` is read before the download and obeyed; on any error or refusal the day is left alone, with no retries, and prices can be typed in instead. The figures are never exported, published, passed on or committed, and tests use only small hand-made sheets. If the exchange's terms, its `robots.txt` or the page change, or the site starts refusing, stop using it and fall back to typed-in prices.
- Cboe: its website terms allow downloading one copy of the materials for personal non-commercial use and forbid redistribution or building products from them. The VIX history files are used only inside the owner's private dashboard, one download per file and day by the scheduled check (a retry follows only an attempt that failed), with only a short tail kept as the raw copy. Cboe's data never goes into screenshots, docs, sample files or any public page. The put/call ratios, which Cboe shows only on a web page, are not scraped.
- SEC EDGAR: [no more than 10 requests a second](https://www.sec.gov/edgar/searchedgar/accessing-edgar-data.htm), and every request must [declare who is making it](https://www.sec.gov/os/accessing-edgar-data). The contact name and email are required settings for each user: nothing is requested from the SEC until both are set, they are sent only in the request header the SEC asks for, and they are never written to the saved raw answers, messages or logs. The request rate is a setting that cannot be raised above 10 a second, a refusal (403 or 429) stops the run's further SEC requests with a plain note instead of retrying at once, and filing documents are downloaded only from the SEC's own filing archive.
- News: store headlines, short summaries and links only. Never store or show full articles.

## Broker terms

- Use only each broker's official API, under its published API terms. No scraping of broker websites and no automating of broker apps.
- One owner, one broker connection. Connections are never shared.
- API keys get trading and read rights only, never withdrawal or transfer rights.

## AI provider terms

OpenAI's usage policies prohibit [automation of high-stakes decisions in sensitive areas without human review](https://openai.com/policies/usage-policies?swcfpc=1), listing financial activities, and [building or offering AI tools that provide others with tailored advice that requires a licence](https://openai.com/am/policies/usage-policies/). Other providers have similar rules.

Design rules:

- Every order needs the owner's explicit approval. The AI explains and summarises; written rules decide.
- The tool serves only its owner. It does not give advice to other people.
- Each user uses their own AI provider key and accepts that provider's terms.

## Trademarks

Names such as S&P 500, OpenAI, Telegram, and broker and data provider names are trademarks of their owners. They are used only to say what the project works with. No third-party logos are used, and none of these names may appear in the project's name or branding. The project is not affiliated with any of them.

## Privacy

Each copy is self-hosted, and all data stays with its owner. The project includes no telemetry and sends nothing to its maintainers. Anyone who hosts it for other people becomes responsible for their personal data under the GDPR and similar laws.

## Tax profiles

Tax figures are informational records to help with filing, not tax advice. The Poland profile follows the rules described in the bot spec; each owner must confirm them with a qualified adviser.

## What needs legal advice first

- Charging for the software or offering it as a hosted service.
- Sharing signals, scores or trade ideas publicly, even for free.
- Running it on anyone else's money.
- Any commercial use of the Congress module.
- Redistributing market data.
