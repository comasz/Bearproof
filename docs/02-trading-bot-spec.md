# Trading bot specification

> Part of Bearproof, licensed under Apache-2.0. This is software, not financial, investment or tax advice. See [DISCLAIMER.md](../DISCLAIMER.md) and [legal-and-compliance.md](legal-and-compliance.md).

Companion document: [01-dashboard-spec.md](01-dashboard-spec.md). Build the dashboard first; this bot reads its scores.

## Purpose, scope and hard limits

Build a bot that turns the Market Risk Dashboard's scores and signals into exact, sized order proposals, sends each one to its owner on Telegram, and places it only after they tap Approve. It covers the full cycle: protecting positions, trimming risk, buying back in, and opening new positions.

**Context:** each copy has one owner who self-hosts it and trades only their own account, in stocks and ETFs on global exchanges. Base currency and tax profile are settings (defaults: PLN and Poland). The broker is not chosen yet, so the bot talks to brokers through one adapter layer (see Broker connection). Data is free only, which means some signals arrive late. The design must allow faster paid data later.

**The bot must never:**

- Place, change or cancel any order without the owner's explicit approval of that exact order.
- Use margin, leverage, short selling, options, CFDs or any product that can lose more than its cost.
- Act on AI text alone. Every trade must come from a written rule that the AI may explain but not invent.
- Trade on stale data: quotes older than 15 minutes, or a risk score older than the last scheduled run.
- Enter orders outside regular market hours, or lower a trigger just to get an order accepted.
- Lower an existing protective stop, or cancel one, without a separate explicit approval.
- Retry a failed order without first checking whether the first attempt went through.
- Move money in or out of the account. Its API keys must not have withdrawal rights.
- Exceed any of the hard caps in Safety limits, even if the owner approves.
- Publish, broadcast or share its proposals, signals or scores with anyone other than the owner. No group chats, public channels, social media posting or public web pages.
- Trade any account other than the owner's own.

**Honest expectation to state in the README:** this is a rules-based assistant to reduce big losses and keep discipline. It is not expected to beat the market, and the rules must prove themselves in backtests and paper trading before any real money is used.

## How it uses the dashboard

The bot does not compute its own market view. It reads the dashboard's stored risk score, band, per-holding data and signals through the read-only internal API, and the band sets how much risk the bot is allowed to carry.

**What it reads after every dashboard run:** total score and band (rule-based and news-adjusted, both), the 13 group scores, each holding's price, today's high and low, risk label, beta, liquidity flag and suggested stop, new 13F, insider and Congress events, and the AI briefing with its severity flags.

**Risk regime by band (defaults, editable):**

| Band | Max share of portfolio in stocks | Stops | New buys |
| --- | --- | --- | --- |
| Calm | 100% | Normal rules | Allowed |
| Watch | 90% | Normal rules | Only when 3 or more signals agree |
| Elevated | 75% | Tighter: trigger just under today's low | No new High-risk names |
| High | 50% | Tighter; trim High-risk holdings first | None, except gold or cash-like funds |
| Extreme | 25% | Tightest | None, except gold or cash-like funds |

**Implementation rules:**

- Use the rule-based band for all limits. The news-adjusted score can only make the bot more cautious, never less.
- When the band changes, the bot works out the gap between today's stock exposure and the new limit, and drafts the trims needed to close it (see Strategy rules).
- If the dashboard has not published a fresh run, the bot does nothing except keep existing stops in place, and sends a Telegram warning.

## Strategy rules

Five rule sets, applied in this order every time the dashboard publishes: protect, de-risk, exit, re-enter, then open new positions. All numbers are starting defaults that must be tested in backtests and paper trading, and all live in a settings file.

**1. Protect (every position, every day after the close)**

- Every position must have a protective stop. Use the dashboard's stop rules: trigger at the lower of 2% below the close or 0.5% below today's low, with a 5%, 7% or 10% limit buffer by type, and stop market orders only for the most heavily traded large caps.
- Stops only move up. If today's suggested trigger is higher than the live one, draft a modify order; if lower, keep the live one.
- A position with no live stop at the broker is flagged on every run until fixed.

**2. De-risk (when the band rises or exposure is above the band's limit)**

- Work out how much stock exposure must be sold to get under the new limit.
- Sell in this order: High-risk label first, then Medium, then Lower. Within a label, sell positions with a loss first (they reduce capital gains tax in most tax profiles, including Poland's flat 19%), then the smallest gains.
- Prefer trimming several positions part-way over selling one completely, unless a position is smaller than 2% of the portfolio.
- In the High and Extreme bands, up to half of the sale proceeds may be proposed into a gold fund. The rest stays in cash.

**3. Exit (per position)**

- The stop is hit (the broker does this automatically).
- Severity 3 news on the company (fraud, guidance cut of more than 10%, auditor resignation): draft a full exit for review the same day.
- The reason for buying is gone (for example, the insiders who bought have sold): draft a full exit.
- No progress: a position bought by the bot that is not above its entry price after 60 trading days.

**4. Re-enter (after de-risking)**

- Only when the band has dropped at least one level and stayed there for 5 trading days.
- Buy back in three equal parts, at least 5 trading days apart, starting with Lower-risk holdings.
- Stop re-entering immediately if the band rises again.

**5. New positions (only in Calm or Watch bands)**

A stock becomes a candidate when at least two independent signals agree (three in the Watch band):

- Insider cluster: 3 or more company insiders bought on the open market within 30 days (Form 4).
- Big investor build-up: 3 or more 13F funds raised their stake last quarter.
- Congress buying: 2 or more members bought within 60 days, counted from the disclosure date, not the trade date.
- Trend: the price is above its 50-day and 200-day averages.
- No severity 2 or 3 negative news in the last 10 days.

Position size: the amount lost if the stop is hit must be no more than 1% of the portfolio, with a cap of 10% of the portfolio per stock and 25% per sector or theme. Buy with limit orders only, never market orders.

With free data, options flow is end-of-day only, so it counts as background context and never as one of the agreeing signals.

## Order handling

Every order goes through the same pre-trade checks just before it is sent, using a live quote. Several of these rules prevent common problems with stop orders entered by hand.

**When orders may be sent:**

- Regular market hours only, from 15 minutes after the open until 15 minutes before the close of that order's exchange.
- On half days (for example the US day after Thanksgiving, which closes at 13:00 New York time), only in the first half of the session.
- Use an exchange calendar per market (holidays, half days, time zones, daylight saving). Outside the window, the approved order waits and is re-checked at the next window.

**Pre-trade checks (all must pass):**

1. The quote is less than 15 minutes old and the market is open.
2. The bid/ask spread is normal: under 0.5% for liquid names, under 2% for names flagged as thin. A wide spread after hours is what causes "trigger price must be below the bid price" rejections.
3. For a sell stop, the trigger is below the current bid. If not, the price has already fallen through the trigger: tell the owner and ask whether to sell now with a limit order, or wait. Never lower the trigger by itself to force the order through.
4. The price has not moved more than 1% since the owner approved. If it has, redraft and ask again.
5. All hard caps in Safety limits still hold after this order.
6. Enough cash in the right currency for a buy.

**Order types:**

| Purpose | Type | Notes |
| --- | --- | --- |
| Protective stop | Stop limit | Limit buffer 5%, 7% or 10% below the trigger by type |
| Protective stop, most heavily traded large caps | Stop market | Always fills; price not guaranteed |
| Trim or exit | Limit | At the bid, or slightly below it for thin names |
| New buy or re-entry | Limit | At the ask, plus a small allowance for thin names |
| Never | Market buy | Risk of a bad fill in a fast market |

Time in force: good-til-cancelled, or good-til-date 30 days out where the broker requires a date. The bot re-checks every live order daily.

**Fills and errors:**

- Give every order a unique client order ID and store it before sending.
- If a request times out or fails, first look up open and recent orders to see whether it went through. Some broker APIs are [not idempotent](https://docs.trading212.com/api/equity-orders.md): sending the same request twice can create two orders.
- Partial fills: record the filled part, and propose the remainder as a new order for approval.
- Rejections: store the broker's message word for word and send it to the owner with a plain explanation.
- Watch for broker quirks behind the adapter. For example, [Trading 212 orders run only in the main account currency](https://docs.trading212.com/api/orders), and the [Interactive Brokers API does not support fractional shares](https://www.interactivebrokers.com/campus/ibkr-api-page/order-types/) for stocks.

## Broker connection

The broker is still open, so the bot talks to every broker through one adapter with the same small set of actions. Start on a paper (demo) account; pick the live broker only once paper trading has passed.

**Adapter actions (the same for every broker):** get account and cash by currency, get positions, get a live quote with bid and ask, place order, modify order, cancel order, get order status, get fills, list open orders. Each broker gets its own adapter behind this interface, plus a paper adapter that simulates fills for testing.

**Example candidates for an account held by a Poland resident (the first supported tax profile). Check availability for your own country:**

| Broker | Personal trading API | Paper or demo | Notes |
| --- | --- | --- | --- |
| Interactive Brokers | Yes. [Almost any order type available in its platform can be placed through the API](https://interactivebrokers.com/campus/trading-lessons/python-placing-orders) | [Paper account](https://www.interactivebrokers.com/docs/tws-api/doc/notes-limitations/tws-api-limitations), though fills there are simulated and can differ from live | Widest global access. As a foreign broker it does not send the Polish PIT-8C tax form, so [gains are calculated yourself](https://freenance.io/taxes/tax-guide-for-investors-poland-2026/). Confirm account opening for Polish residents |
| Trading 212 | Yes. [Limit, stop and stop-limit orders now work on real-money accounts](https://community.trading212.com/t/trading-212-api-update/87988?page=8) | [Demo server](https://apis.io/apis/trading212/trading212-orders-api/) | [Invest and Stocks ISA accounts only](https://docs.trading212.com/); keys can be [restricted to set IP addresses](https://docs.trading212.com/api.md); tight rate limits ([one stop order every 2 seconds](https://docs.trading212.com/api/equity-orders.md)) |
| Saxo | Yes. [Direct retail clients may use its OpenAPI for personal use](https://saxobank.zendesk.com/hc/en-us/articles/4416505486481-Can-I-use-OpenAPI-for-personal-use) | SIM environment; [an app must be tested there before live access is requested](https://developer.saxobank.com/openapi/learn/direct-clients-request-for-openapi-application-credentials-for-the-live-environ) | Approval step before going live |
| XTB | No. [API access was switched off on 14 March 2025](https://www.xtb.com/cy/help-center/our-platforms-2/do-you-offer-api-2) | None | Polish broker that [sends PIT-8C automatically](https://takeprofitapp.com/en/learn/belka-tax-trading-poland-2026), but cannot be automated |

**Default:** build the paper adapter first, then the Interactive Brokers adapter against its paper account. Keep a Trading 212 adapter as the second option.

**Broker terms:** every adapter must use the broker's official API under its published API terms. Never scrape broker websites or automate their apps, and never share one person's broker connection with anyone else.

**Permissions and keys:**

- Trading and read permissions only. No withdrawal or transfer rights.
- Restrict API keys to the server's IP address where the broker allows it.
- Store keys in the secrets store, rotate them every 90 days, and never log them.
- Paper and live keys are kept apart, and live trading needs a separate switch in settings plus a Telegram confirmation to turn on.

## Safety limits, approval and kill switch

Every order follows one approval path, hard caps hold even after the owner approves, and one Telegram command stops the bot without removing any protection.

![Order approval flow](images/bot-approval-flow.png)

**Approval flow (same as the diagram above):**

1. A strategy rule fires.
2. The bot drafts the order: size, type, prices.
3. Pre-trade checks run. If any fails: stop and log, and the owner gets the reason. Nothing is sent.
4. If checks pass: a Telegram card with Approve, Reject and Edit buttons.
5. If the owner does not approve within 15 minutes (or rejects): stop and log, and the owner gets the reason. Nothing is sent.
6. If approved: a fresh price check. If the price moved more than 1%, redraft and ask again.
7. Send to the broker with a unique order ID.
8. Confirm and log: fill, fees, tax record.

Both "no" paths end in the same place: nothing is sent, and the owner is told why.

**The Telegram approval card shows:** buy or sell, ticker and exchange, quantity, order type, trigger and limit, estimated value in PLN and in the trade currency, the rule that fired in one sentence, the current risk band, the effect on stock exposure, the estimated tax effect, and when the card expires. Buttons: Approve, Reject, Edit (change quantity or prices within the rules).

**Hard caps (defaults). Approval cannot override them; changing them in settings needs a Telegram confirmation:**

| Cap | Default |
| --- | --- |
| Single order size | 10% of the portfolio |
| Orders placed by the bot per day | 10 |
| Total traded per day | 25% of the portfolio |
| Loss in a day before new buys pause | 3% of the portfolio |
| Loss in a week before the bot pauses fully | 7% of the portfolio |
| One stock / one sector or theme | 10% / 25% of the portfolio |
| Approval expiry | 15 minutes |
| Data freshness | Quotes under 15 minutes old; score from the latest scheduled run |

**Kill switch:** a /stop command in Telegram (and a button on the dashboard) stops all new proposals and cancels pending buy orders placed by the bot. It leaves protective stops in place, because removing them would add risk. Restarting with /resume needs a confirmation.

**Automatic pause (with an alert) when:** a loss cap is hit, the broker returns 3 errors within an hour, the bot's heartbeat is missed, or the bot's records disagree with the broker's positions or open orders.

**Telegram security:** answer only the owner's own chat ID. Each approval button carries a one-time code for that single order, so an old or forwarded button cannot approve anything. Optionally ask for a PIN on orders above a set PLN amount.

**Reconciliation:** every hour during market hours, compare the bot's records with the broker's positions, cash and open orders. Any difference pauses the bot until the owner checks it.

## Backtesting, paper trading and going live

Real money is used only after the rules pass a backtest and at least 8 weeks of paper trading, and then only with up to 10% of capital for the first 4 weeks.

![Go-live roadmap](images/bot-go-live-roadmap.png)

**Stages (same as the diagram above):** Backtest (history 2015 to now, including the 2018, 2020 and 2022 drops), then Gate 1 (smaller worst drop than holding the S&P 500), then Paper trading (at least 8 weeks, fake money, real quotes and rules), then Gate 2, the real-money gate (zero unintended orders, every check tested), then Small live (10% of capital max, for 4 weeks, every order approved), then Gate 3 (live fills match paper, records match broker), then Normal use (all caps still apply, monthly rule review, kill switch ready).

Gate 2 matters most: it is the first point where real money is at risk.

**Backtest rules:**

- Run the same strategy code that will trade live. No separate backtest copy.
- Cover 2015 to today, and report Q4 2018, the 2020 crash and 2022 separately.
- No look-ahead: each simulated day may only use data published by that day. Congress trades count from their disclosure date, 13F holdings from their filing date, and economic data from its release date.
- Include costs: commissions, the bid/ask spread, currency conversion and a slippage allowance (default 0.1% for liquid names, 0.5% for thin ones). A stop-limit order that gaps below its limit counts as not filled.
- Compare against simply holding the S&P 500 in PLN, and against holding the owner's current portfolio unchanged.
- Report: total return, worst drop from a peak, time to recover, number of trades, how often a stop sold and the price recovered within 10 days, and estimated tax paid.
- Avoid over-tuning: adjust the settings using 2015 to 2021 only, then test once on 2022 to today without changing anything.

**Gates:**

| Gate | Pass when |
| --- | --- |
| 1: backtest to paper | Worst drop is smaller than holding the S&P 500 in at least two of the three sell-offs, and no day has more than 10 orders |
| 2: paper to small live | At least 8 weeks, zero unintended orders, every pre-trade check and hard cap has fired at least once in testing, and the owner is comfortable with the approval flow |
| 3: small live to normal use | At least 4 weeks, fills within the expected slippage, no reconciliation differences, tax records match the broker statements |

**Notes:**

- Paper fills are simulated; Interactive Brokers warns that [paper execution is not indicative of real trading](https://www.interactivebrokers.com/campus/ibkr-api-page/order-types/). That is why Gate 3 exists.
- Any breach of a hard cap or any unintended order in live trading sends the bot straight back to paper trading until the cause is fixed.

## Logging, reporting and tax records

Every decision is recorded with the data behind it, and the bot produces a year-end report ready for the Polish PIT-38 return. This matters most with a foreign broker, which leaves the tax calculation to the owner.

**Decision log (kept forever, append-only):** for every proposal, store the rule that fired, the dashboard score and band at that moment, the quote used, the order drafted, the owner's answer and when, what was sent to the broker, the broker's reply, and each fill with price, fees and time.

**Reports:**

- Weekly on Telegram: trades made, proposals rejected, open positions, stops in place, result versus simply holding the S&P 500.
- Monthly in the dashboard: the same, plus which rules fired most and how those trades turned out.

**Polish tax profile (in PLN, informational only, not tax advice):**

- Capital gains and dividends are [taxed at a flat 19% in Poland](https://taxsummaries.pwc.com/poland/individual/taxes-on-personal-income).
- For every buy, sell, fee and dividend, store the amount in the original currency and in PLN at the official NBP rate, [as foreign-broker gains are converted at the NBP rate](https://takeprofitapp.com/en/learn/belka-tax-how-to-avoid-poland-2026). Use the rate from the business day before each transaction, and have an accountant confirm the rule.
- Match sales to purchases first in, first out (FIFO) by default; [FIFO is the standard method for Polish investors](https://www.financemagnates.com/forex/brokers/xtb-lets-polish-investors-pick-which-shares-to-sell-bypassing-fifo-tax-rule/).
- Foreign dividends: record the tax already withheld abroad. With a foreign broker they go on [PIT-38 with the PIT/ZG attachment](https://freenance.io/taxes/tax-guide-for-investors-poland-2026/). Remind the owner to file a W-8BEN form, since without it [US dividends lose 30% instead of 15%](https://takeprofitapp.com/en/learn/foreign-dividends-tax-poland-2026).
- Year-end export (CSV and PDF): total proceeds, total costs, gain or loss, dividends and foreign tax by country, ready for PIT-38. The [return is due by 30 April](https://www.mbank.pl/pdf/ind/inwestycje/klienci-informacja-podatkowa-20201127.pdf), and it should be filed even in a loss year so the loss can be used later.
- The De-risk rule's preference for selling losers first should show the estimated tax effect on each proposal.

**Compliance:** see [legal-and-compliance.md](legal-and-compliance.md). In short: personal account only, never managing anyone else's money; follow each broker's API terms; the bot gives rule-based proposals, not financial advice; tax treatment must be confirmed with a qualified tax adviser.

## Build phases and acceptance checklist

Build the bot only after the dashboard's risk engine and Telegram alerts are working, since the bot depends on both. Run it in the same server and codebase as the dashboard, as a separate service with its own logs.

**Build phases:**

1. Settings and decision log: every rule value in one settings file, and the append-only log.
2. Paper broker adapter: simulated account, positions, quotes and fills.
3. Strategy engine: the five rule sets, producing draft orders only.
4. Pre-trade checks and hard caps.
5. Telegram approval flow: order cards, Approve, Reject and Edit buttons, expiry, kill switch.
6. Backtester: replays history through the same strategy engine.
7. Real broker adapter (Interactive Brokers paper first).
8. Tax records and reports.

**Acceptance checklist:**

- [ ] With the broker unreachable, the bot sends a warning and places nothing.
- [ ] No order reaches the broker without an Approve tap on that exact order.
- [ ] An approval older than 15 minutes, or a price move of more than 1% since approval, forces a redraft.
- [ ] A sell stop with a trigger above the bid is never sent; the owner gets a clear message instead.
- [ ] No order is sent outside the trading window, including on half days.
- [ ] A simulated timeout never results in a duplicate order.
- [ ] Every hard cap blocks an order that breaks it, even after approval.
- [ ] The kill switch stops new proposals and cancels pending buys, but leaves protective stops in place.
- [ ] A Congress-trade signal is dated by its disclosure date in both live use and backtests.
- [ ] The backtest and the paper trading use the same strategy code.
- [ ] The year-end tax export matches a hand calculation for at least three test trades, including one in USD and one with a dividend.
- [ ] Turning on live trading needs both the settings switch and a Telegram confirmation.
- [ ] The bot refuses to send anything to a chat other than the configured private chat.
