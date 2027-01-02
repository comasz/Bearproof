# Dashboard specification

> Part of Bearproof, licensed under Apache-2.0. This is software, not financial, investment or tax advice. See [DISCLAIMER.md](../DISCLAIMER.md) and [legal-and-compliance.md](legal-and-compliance.md).

## Purpose and scope

Build a one-screen web dashboard that tells its owner, in plain language, how risky the market is right now, which of their holdings are most exposed, and what their rules say to do about it. An AI analyst refreshes the picture four times a day from free data sources.

**Who it is for:** a private investor who self-hosts their own copy and uses it only for their own money. Each copy has one owner. It covers stocks and ETFs on global exchanges (US, Canada, Poland, Germany and others). The base currency is a setting (default PLN), with the original currency shown next to every value.

**Tax profiles:** Poland (PLN, PIT-38) is the first supported tax profile. Other countries can be added as separate profiles later. Tax figures are informational only.

**What it does:**

- Tracks a watchlist and real holdings that the owner adds by hand.
- Scores market risk from 0 to 100 using a rules-based early-warning model (13 indicator groups, see Risk model).
- Shows a suggested stop level for every holding, recalculated after each close.
- Follows big investors (13F and insider filings), members of the US Congress, options activity and world events, and explains what each means for risk.
- Sends Telegram alerts to the owner's private chat when something important changes. It never posts to groups or public channels.
- Publishes its scores and signals so the separate trading bot can read them.

**What it is not:**

- Not a trading terminal. It never places orders; the bot does that, with approval.
- Not a price predictor. It shows evidence and rules, not forecasts.
- Not financial advice. Every screen carries a short note saying so.

**Design principle:** every number on screen comes with one plain sentence saying what it means and whether it is good or bad. Colour is never the only signal; there is always a word too (Calm, Watch, Elevated, High, Extreme).

**Budget constraint:** free data only for now. Some data is delayed as a result (options activity is end of day; Congress trades can be disclosed weeks after they happen). The dashboard must show how old each piece of data is, and the design must allow paid feeds to be plugged in later without rework.

## Screen layout

The main view fits on one phone screen and answers three questions in order: how risky is it, what do I own that is exposed, and what is coming up. Everything else sits below it in collapsible Details panels.

**Main view, top to bottom:**

1. **Risk banner.** A large score (0 to 100), its band word, an arrow showing the change since yesterday, and one sentence explaining the biggest reason. Example: "62, Elevated, up 2. Credit markets are getting nervous and volatility is above normal."
2. **What to do today.** One to three actions taken from the rules, never invented by the AI. Example: "Risk band is Elevated: check that every High-risk holding has a stop set."
3. **Holdings table.** One row per holding: ticker and name, value in the base currency, share of the portfolio, today's change, risk label (Lower, Medium, High) with a one-line reason, suggested stop trigger and limit, distance from price to stop in %, and whether a stop is actually set (the owner ticks this).
4. **Next three key dates.** Central bank decisions (Fed, ECB, NBP), inflation and jobs releases, earnings of held companies, monthly options expiry, and market holidays or half days. Each with a one-line "why it matters".
5. **Signal tiles.** Six small tiles, each with a traffic light, a word and one line: Volatility, Credit, Market breadth, Big investors, Congress, World events.
6. **Latest AI briefing.** At most five bullets, the time it was written, and a link to every source it used.

**Details panels (collapsed by default):** the full indicator table grouped by the 13 groups, charts of the risk score history, VIX and the high-yield credit spread, the list of recent Congress trades, recent insider buys and sells in held stocks (cluster buys marked), new 5% stakes and 13F changes, and the settings page.

**Design rules:**

- Plain words first. Every technical term (hedge, yield, T-bill, put/call ratio, spread, 13F, beta) gets a dotted underline and a hover or tap definition of one or two sentences, taken from one shared glossary.
- Colour plus word, always. Green, amber and red are never used alone.
- Mobile first. Most checks happen on a phone. Tap targets are large and tables scroll sideways rather than shrinking text.
- Every number shows its "as of" time. Data older than its expected refresh turns grey with a "stale" tag.
- No more than seven items in any list on the main view. Round numbers sensibly (two decimals for prices, none for the risk score).
- Light and dark themes. A calm, sparse look; no flashing, no ticker tape.

## Watchlist and holdings

The owner adds any stock or ETF by ticker or name. Each one gets a risk label, a suggested stop and a liquidity check, all recalculated automatically after its market closes.

**Adding a stock:**

- A search box that finds tickers by symbol or company name across exchanges (US, TSX, Warsaw GPW, XETRA, London and others). The result shows the exchange and currency so the owner picks the right listing (for example TSLA in New York versus the TSLA CDR in Toronto).
- Fields: ticker, exchange, quantity (blank means watch only), average cost per share, purchase date, notes, theme tags (optional).
- Bulk import from a CSV file with the same columns, with `task import-holdings -- FILE.csv` (see the dev tooling guide: it shows what it would do and keeps nothing until you add `--save`). A read-only broker sync can be added later through the bot's broker layer.
- Edit and delete from the same row. Every change is kept in a history log.
- The Holdings page (second item of the menu at the bottom of every signed-in page) has a form to add a holding with an exchange picker, and one section per holding with forms to change its quantity, average cost, purchase date and note, replace its theme tags, record or remove its stop, and enter an end-of-day price by hand. They check the entry with the same rules as the CSV imports and, when something is wrong, show the page again with the reason in plain words and change nothing. Ticker and exchange cannot be changed on a row; add the right listing instead. Each holding also has a delete link that opens an "are you sure" page; only the form on that page deletes, and it removes the holding with its theme tags and recorded stop while the change stays in the history log. It changes nothing at the broker. A "Bring in a CSV" form takes pasted CSV text for holdings, prices or stops (the columns of the import commands) and first shows what would be saved and what would be skipped, by line number, without keeping anything; a "Save these rows" button on that page then saves the very text that was shown. The text is held to the same 2 MB cap as a file, and a file picker is not offered. Each form needs the signed-in session's form token and a matching origin; the CSV forms are read only for a signed-in visitor.

**Calculated for every holding:**

- Value in the base currency using a live exchange rate for display. For tax records, store the official NBP rate from the business day before each purchase or sale.
- Share of the portfolio, gain or loss in % and in the base currency.
- Today's high, low and close; 20-day average daily range; beta against the S&P 500.
- Average daily volume. Below a set threshold (default 50,000 shares a day) the row shows a "Thin trading: check the price in your broker before acting" tag.
- Theme tags (for example semiconductors, crypto-linked, defence, broad index) so the dashboard can show concentration by theme.

**Risk label rules (defaults, editable in settings):**

| Label | When | Shown reason example |
| --- | --- | --- |
| High | Beta above 1.5, or crypto-linked, or more than 15% of the portfolio | "Moves about twice as much as the market" |
| Medium | Beta 1.0 to 1.5, or a single sector or single country | "One sector, so it can fall with that sector" |
| Lower | Broad index funds with beta near 1 or below | "Spread across hundreds of companies" |

**Stop suggestion rules (defaults, editable in settings):**

1. Trigger = the lower of two prices: 2% below the last close, or 0.5% below today's low. This keeps the stop out of the normal daily swing.
2. Limit buffer below the trigger, by type: 5% for broad index and country ETFs, 7% for sector ETFs and large single stocks, 10% for crypto-linked and thinly traded names.
3. For the most heavily traded large caps, suggest a stop market order (no limit) instead.
4. Show the result as "Trigger X, Limit Y, X% below today's close".
5. Always add the note "Enter during market hours, at least 15 minutes after the open. Before the open or after the close the broker's bid is unreliable and the order may be rejected." This prevents a common broker rejection ("trigger price must be below the bid price") when orders are entered after hours.
6. Never suggest moving an existing stop lower. Stops only move up as the price rises, unless the owner changes them by hand.

**How the stop rules are built.** `bearproof.risk.stops.suggest_stop` takes the last close, today's low (or nothing when it is not known), the kind of holding and, if the owner already has one, the stop that is set. It returns the trigger, the limit (none for a stop market order), the percent the trigger is below the close, the one-line summary above and the entry note. It only works out a suggestion; it never places or changes an order.

- Every number is a setting under `[stops]`: the 2% and 0.5% distances, the three limit buffers (`limit_buffer_broad_percent` 5, `limit_buffer_sector_percent` 7, `limit_buffer_speculative_percent` 10) and the rounding (two decimals, four for prices below 1). The known example is a test: close 40.55, today's low 39.50, broad ETF gives trigger 39.30 and limit 37.34.
- The kind of holding chooses the buffer: broad index and country funds, sector funds and large single stocks, or crypto-linked and thinly traded names. Which kind a holding is, and which large caps get a stop market order, comes from the liquidity and theme work that follows; the rule takes both as inputs.
- Without a known low the 2% rule alone is used and the suggestion says so. A low above the close, or a price that is not a positive number, is refused in plain words instead of guessed. The trigger is always below the close and the limit below the trigger, even for very small prices.
- An existing stop that is higher than the new suggestion is kept as it is, with a note that stops are never moved down. A higher suggestion is shown as a raise for the owner to enter by hand.
- The day's low is kept with the latest price of each listing (Finnhub, Stooq and Alpha Vantage send it). A price from a provider without one, and a price typed in by hand, has no low. How the suggestion is put together for each holding, and what the overview shows of it, is described under the holding analysis below.

**How the liquidity check and beta are built.** `bearproof.risk.liquidity.check_liquidity` takes a listing's recent daily bars (day, high, low, close, volume) and `bearproof.risk.beta.compute_beta` takes its daily closes and the S&P 500's. They only read figures; the history they read is kept as described below.

- Every number is a setting under `[liquidity]`: `thin_volume_shares` (50,000), `heavy_volume_shares` (10,000,000), `average_days` (20) and `min_days` (5) for the volume and range averages, and `beta_days` (250), `beta_min_returns` (60) and `beta_max_gap_days` (5) for beta. The heavy line is a starting point to adjust, not advice.
- Average daily volume is taken over the last 20 trading days. A day with no volume figure is left out; a day that really traded nothing counts as zero. Below the thin line the holding gets the tag "Thin trading: check the price in your broker before acting". At or above the heavy line it counts as heavily traded, which is what lets the stop rules suggest a stop market order. A thinly traded holding always gets the widest limit buffer (the crypto-linked and thinly traded kind).
- The average daily range is the day's high minus its low as a percent of the close, averaged over the same days. A day whose prices make no sense (a low above the high, a price at or below zero) is left out rather than corrected.
- With fewer than `min_days` days of data, volume and range are shown as unknown, not as thin and not as zero.
- Beta is the covariance of the holding's daily returns with the S&P 500's, divided by the variance of the market's. Only days both traded are used, so different exchange holidays never pair a return with the wrong day; a return across a gap of more than 5 calendar days is left out. With under 60 shared returns, or a market that did not move at all, no beta is given and the reason says so; it is never replaced by 1. Closes must be adjusted for splits.
- **Daily price history.** `bearproof.db.bars.BarStore` keeps one bar per listing and trading day (high, low, close, volume, source) and the daily closes of the S&P 500, so these figures can be worked out from stored data. A day saved again replaces the earlier one, and a bar with a price that is not positive, a high below its low or a negative volume is refused before anything is written, so a damaged answer never leaves half a history behind. Prices are kept exactly, as text.
- What fills it: the Warsaw archive (one day per download, so Warsaw history grows a day at a time), Stooq (Warsaw, when it allows it) and Alpha Vantage (Toronto, London, Xetra) already send recent days with each price, and those days are kept (Stooq is now asked for about a year, enough for beta; Alpha Vantage's free answer holds about 100 days, enough for the 60-return minimum). A day with an unusable price is left out of the history and never affects the latest price. The S&P 500 closes come from the same FRED request as the trend indicators, asked for `beta_days` plus one closes, and are kept whenever the profile expects one of those indicators. A failed fetch leaves what was kept in place.
- Not built yet: US listings have no daily history (Finnhub's free plan sends only the latest quote, and Stooq blocks automated downloads), so for them volume, daily range and beta show as unknown and no holding is called thin.

**How a holding is analysed.** `bearproof.risk.holding_analysis` joins the rules above for one holding, from stored data only (`build_holding_analysis` reads, `analyse_holding` works on what it is given). It never fetches, saves or places anything.

- The liquidity check and beta read the listing's stored daily bars and the stored S&P 500 closes. A thinly traded holding gets the widest limit buffer; a heavily traded one gets a stop market order with no limit.
- The stop comes from the latest stored price. Today's low is used only when that price is an end-of-day one, because an intraday low can still fall; with an intraday price only the 2% rule is used and the note says it will be worked out again after the close. London prices are turned into pounds first, so the stop is in the same unit as the price shown.
- A price that is missing, older than `web.price_max_age_hours`, dated more than an hour ahead of now, not above zero, or with a low above the close gives no stop. The reason is written in plain words and shown in the stop column, because a suggestion built on a wrong or old price would look precise and mislead.
- The kind of holding (broad fund, sector fund or large stock, speculative) comes from its theme tags, described under theme tags below. A holding with no tags uses the sector buffer (7%) unless it is thinly traded (10%), and the analysis notes that the kind is assumed.
- A stop the owner has recorded as set at the broker is passed in as the existing stop, so the suggestion never moves it down (see how set stops are tracked below).

**How set stops are tracked.** The owner tells the dashboard which stops are set at the broker; it never reads them from a broker and never places, changes or cancels an order. `bearproof.db.stops.StopStore` keeps at most one stop per holding: the trigger, the limit (empty for a stop market order) and the day it was set. Having a recorded stop is the owner's tick for "Stop set?"; clearing it removes the tick. Deleting a holding deletes its stop.

- Entry is by a CSV file read by `bearproof.stops_import` with the columns `ticker`, `exchange`, `trigger`, `limit`, `date` and `set` (the exchange may come from a ticker suffix; a blank date means today; `set` is `yes` by default and `no` clears the stop). A bad row is skipped and explained by line number, a holding that is not in the list is skipped and named, and a ticker repeated in one file is reported. Parsing never touches the database. Run it with `task import-stops -- FILE.csv`; it shows the result first and keeps nothing until you add `--save`. The Holdings page has a form to record or remove one stop at a time. The date you enter is checked against today in your time zone.
- A stop is refused when the trigger or limit is not a number above zero, when the limit is above the trigger, or when its date is in the future. Prices are written in the unit the overview shows, so London stops are in pounds; a London trigger more than five times the latest stored price is refused with a reminder, because it is almost always pence.
- The overview shows "Yes" with the recorded trigger, limit and date, or "No". It says so when the price is at or below the trigger, so the owner checks the order at the broker. When the recorded stop is higher than the new suggestion, the suggestion column shows the recorded stop and says to keep it; a lower recorded stop is shown as a raise to enter by hand.

**How theme tags and concentration are built.** A holding can carry theme tags, typed by the owner (for example `semiconductors`, `crypto-linked`, `defence`, `broad index`). `bearproof.db.themes.ThemeStore` keeps them, `bearproof.risk.themes` cleans them and `bearproof.risk.concentration` works with them. Nothing here fetches data or places anything.

- A tag is cleaned to one form (lower case, single spaces), so "Broad Index" and "broad  index" are the same tag. A tag can hold letters, digits, spaces and hyphens, up to 40 characters; anything else is refused with a plain explanation, and one bad tag leaves the holding's earlier tags in place. A holding has at most `themes.max_tags_per_holding` tags (6; 20 is the ceiling). Deleting a holding deletes its tags.
- Tags come in with the holdings file: an optional `themes` column holds the tags of a row separated by semicolons or commas. A row with a bad tag is skipped and explained by line number like any other bad row, and a row already in the list keeps the tags it has.
- **Kind of holding.** A speculative tag (`themes.speculative_tags`, default `crypto-linked`) gives the widest limit buffer, a broad tag (`themes.broad_tags`, default `broad index` and `country fund`) the narrow one, and any other tag the middle one. When tags disagree the widest buffer wins. A thinly traded holding still gets the widest buffer whatever its tags.
- **Concentration.** The share of each tag is the value of the holdings carrying it, as a percent of the value of all holdings that could be valued; a holding with no price or exchange rate is left out of both. A holding with several tags counts in full under each, so the shares of different themes can add up to more than 100% and the panel says so. Holdings without a tag are listed with their share, so a gap in tagging is visible.
- A theme at or above `themes.concentration_warn_percent` (40, a starting point to adjust, not advice) is pointed out in words in the Details panel "Concentration by theme" and as one line in "What to do today". Broad-fund tags are never pointed out, because a broad index fund is the opposite of a concentration.
- Not built yet: a page to edit tags by hand (tags come from the holdings file for now), and concentration by country.

**How the risk label is worked out.** `bearproof.risk.labels.label_holding` gives each valued holding one of Lower, Medium or High and a one-line reason, from three things it already has: its kind (from the theme tags), its beta and its share of the valued portfolio. It is pure: it fetches and saves nothing. The levels are settings under `[labels]` and are starting points to adjust, not advice.

- **High** when any of these holds, and the reason lists every one that applies, the beta one first: the beta is above `high_beta_above` (1.5), so the holding "moves about 2.0 times as much as the market"; it carries a speculative tag (`themes.speculative_tags`, by default `crypto-linked`); or it is worth more than `high_share_percent` (15%) of the valued portfolio. A beta of exactly 1.5 is not above the line.
- **Lower** only for a broad index or country fund (a tag in `themes.broad_tags`) whose beta is known and at most `lower_beta_up_to` (1.1, "near 1 or below"). Its reason is "Spread across many companies, and it has not moved much more than the market".
- **Medium** for everything else: a beta from `medium_beta_from` (1.0) up to the high line, a single sector or theme (the reason names the tags, so it "can fall with that part of the market"), a holding with no tags (treated as one company or sector, and the reason says so), or a broad fund that moves more than 1.1 times the market.
- **A missing figure never lowers a label.** With no beta (US listings have no stored history yet), a broad fund cannot be confirmed as Lower, so it is rated Medium and the reason says that how much it moves is not known yet. A holding with no tags is Medium, never Lower.
- **Size rule and broad funds.** A broad index or country fund is not rated High for its size alone (`broad_funds_exempt_from_size`, on by default), because it is already spread over many companies and, like the concentration panel, the dashboard does not treat it as a concentration. Switch the setting off to apply the 15% rule to every holding. A broad fund can still be High through its beta or a speculative tag.
- Thin trading does not change the label; it has its own tag and widens the stop buffer.
- When the band is Elevated or worse, "What to do today" names the High-risk holdings (up to five) and asks to check that each of them that has no recorded stop has one in place. When every High-risk holding has a recorded stop, it says so and asks to check that each still sits where the owner wants it.

## Risk model

The risk score is built from fixed rules, not from AI opinion. Each indicator is scored 0 (calm), 1 (watch) or 2 (danger) against thresholds stored in settings. Each group's average is multiplied by its weight, and the groups add up to a total from 0 to 100.

**Indicator profiles:** the repo ships the default indicator set below (13 groups). An owner can load their own private profile (indicator list, thresholds, weights) from a file that git ignores, so personal or licensed methodologies never enter the public repo. A loaded profile overrides the defaults wherever they differ.

| Group | What it watches | Example indicators | Default weight |
| --- | --- | --- | --- |
| Market trend | Is the S&P 500 going up or down | Price versus 50 and 200-day averages, drop from the last high | 10 |
| Volatility | How much fear is priced in | VIX level, VIX versus 3-month VIX | 10 |
| Options | Are traders buying protection | Put/call ratio, demand for downside puts | 8 |
| Big investors | What insiders and large funds do | Market-wide insider buying versus selling (Form 4), insider cluster buys, 13F position changes | 8 |
| Positioning | How stretched investors are | Margin debt, fund flows into stock ETFs | 6 |
| Breadth | Are most stocks joining in | % of S&P 500 stocks above their 200-day average, advancers versus decliners | 10 |
| Credit | Are lenders getting nervous | High-yield bond spread and its change over 20 days | 12 |
| Cash and liquidity | Is money flowing in or out | 2-year yield, Fed balance sheet, money market fund assets | 8 |
| Economy | Is the economy slowing | Jobless claims, yield curve (10-year minus 2-year), factory surveys | 10 |
| Sentiment | Mood of individual investors | AAII bull/bear survey | 6 |
| Gold and safe havens | Are people hiding | Gold price trend, gold versus S&P 500, US dollar | 4 |
| Congress | Are lawmakers selling | Net buying versus selling by members over 30 days | 4 |
| History | Does today look like past drops | Similarity to the months before Q4 2018, 2020 and 2022 | 4 |

**Bands (defaults):**

| Score | Band | Plain meaning |
| --- | --- | --- |
| 0 to 24 | Calm | Normal conditions |
| 25 to 44 | Watch | Some warning lights; no action needed |
| 45 to 64 | Elevated | Several warning lights; make sure stops are set |
| 65 to 79 | High | Broad stress; reduce the riskiest positions |
| 80 to 100 | Extreme | Crisis conditions; protect capital first |

**Implementation rules:**

- Store every indicator reading with: value, previous value, as-of time, score (0, 1 or 2), one-line plain note, source name and source link.
- Thresholds and weights live in an editable settings file, not in the code.
- If an indicator's data is missing or stale, leave it out and spread its weight across its group, and show "X of N indicators available" under the score.
- Keep a daily history of the total and of every group so the trend can be charted.
- **World events and news** do not change any indicator. The AI analyst may add or subtract up to 5 points as a separate, labelled "news adjustment", with its reasons and sources shown. The rule-based score and the adjusted score are always both visible.

**How scoring is set up (implemented):**

- Each indicator is scored from its own levels in the settings file, one `[risk.thresholds.<indicator_name>]` section per indicator with `direction` (`higher_is_worse` or `lower_is_worse`), `watch` and `danger`. When higher is worse the watch level must be below the danger level, and the other way round when lower is worse; levels in the wrong order are refused with a plain message.
- A value exactly on a level counts as having reached it, and danger wins over watch. A missing or non-numeric value is never scored: it is left out, as described below.
- An indicator with no levels set is reported in plain words, never guessed. The levels for each built-in indicator are added to the default settings together with the connector that supplies it.
- Readings are stored as history in the database, one row per indicator and as-of time, with the group, value, previous value, score, one-line note, source name and source link (http or https only). The newest reading of each indicator is what the score uses, and the whole history feeds the charts.

**How the total is built (implemented):**

- Weights live under `[risk.weights]` in the settings file, one entry per group, and must add up to 100 (the settings are refused otherwise, with a message that says what they add up to). The defaults are the weights in the table above. A weight of 0 switches a group off: its indicators are not counted at all. A private profile can add groups of its own, as long as the total stays 100.
- A group's points are its average indicator score (0, 1 or 2) divided by 2 and multiplied by its weight, so a group can never add more than its weight. The total is the sum of the group points, and the group points always add up to the total. For display, whole-number group points are rounded so that they also add up to the whole-number total.
- Only the newest reading of each indicator counts. A reading is stale when it is older than `risk.stale_after_days` (default 5 days, which covers a long weekend), or older than the limit for its group in `[risk.stale_after_days_by_group]`, which is longer for weekly and monthly sources. A reading dated more than a day in the future is not trusted. An indicator with no usable reading is left out, and the rest of its group carries its weight: it is never counted as calm.
- A group with no usable indicator at all cannot be averaged. Its weight is spread over the groups that have data, in proportion to their weights, so the total still uses the whole 0 to 100 scale, and the group is shown as having no data.
- If the groups that have data hold less than `risk.min_available_weight_percent` of the total weight (default 50), no total is shown. The dashboard says the score is not available yet and why, instead of stretching a few indicators over the whole scale.
- "X of N indicators available" counts the indicators in groups that are switched on: N is every configured indicator, X is those with a current reading.

**Bands and daily history (implemented):**

- The five bands and their plain meanings are the table above. The first score of each band is a setting under `[risk.bands]` (`watch`, `elevated`, `high`, `extreme`; Calm always starts at 0 and Extreme runs to 100). Each band must start above the one before it, or the settings are refused with a plain message.
- The band is decided from the whole-number score as shown on screen, with halves rounded up. A total of 24.6 is shown as 25 and is a Watch, so the number and the word on the banner never disagree.
- Every day keeps one record: the total, its band, the points of every group (both exact and as the whole numbers that add up to the shown total), how many indicators were available, and when it was worked out. Working the same day out again replaces it, but a result is never replaced by one that was worked out earlier.
- A day on which no total could be given is kept too, with the reason in plain words and no band, so a chart shows a gap instead of a made-up number.
- "Change since yesterday" compares the shown total with the last earlier day that had one, and says which day that was, so a weekend or a gap in the data is not read as no change.

**Working out the score now (implemented):**

- `task score-now` scores what is already stored. It never fetches data. It loads the settings and the private profile, takes the newest stored reading of each expected indicator, works out the total and the group points, and prints a plain summary: the score out of 100 and its band with an "as of" time, the change since the last earlier day that had a total (with that day's date), "X of N indicators available", the points of each group out of its weight, the indicators left out and why (no reading yet, or how many days old it is), and the indicators in switched-on groups that have no levels and so cannot be scored.
- The day it belongs to is the date in the owner's time zone (`general.timezone`). Unless `--dry-run` is given, the day is kept in the score history; running it again the same day replaces that day, but never with an older result. When too little has data, the summary says why and a gap is kept for the day instead of a number.
- A profile or settings problem is explained in plain words, nothing is saved, and the exit code is 1.
- `task fetch-data` and `task fetch-due` run the same scoring after any step that refreshed FRED or Cboe indicators, so the history is filled without a separate task. The report gets a "Risk score" section with the one-line summary (score and band, change since the last scored day, "X of N indicators available", or the reason there is no total), and a "Risk score" run record is written: "all updated" when the day has a total, "finished with problems" when it was kept as a gap, "did not complete" when the step stopped unexpectedly. It is not a scheduled collector of its own; it is skipped when the profile cannot be read (that is reported once) or when only prices and exchange rates ran. It uses only stored readings and never touches an order.

**Overview from stored data (implemented):**

- The main view is drawn from the database on each visit and makes no network calls. Nothing is made up: a part with no data says so, and nothing is shown as zero when it is unknown.
- **Banner.** The latest stored day of the score history. The change is measured from the last earlier day that had a total, and the banner names that day when it is not yesterday ("since Fri 27 Feb"). It says "no earlier score to compare with" for the first score. The one-sentence reason names the (up to two) groups that add the most points. The "as of" time is when the score was worked out, and it is marked "(stale)" after 26 hours. When the latest day was kept without a total, the banner says "No score yet" with the reason; an older score is never shown in its place.
- **Signal tiles.** Each tile gathers its groups: Volatility (volatility and options), Credit (credit), Market breadth (breadth and market trend), Big investors, Congress and World events. A tile uses only readings that are not older than their group's stale limit and not dated in the future. The worst current reading speaks for the tile (score 0 is Calm, 1 is Watch, 2 is Danger; the newest wins a tie), and the tile shows that reading's one-line note and its "as of" time. A tile with no current reading says "No data", and says whether nothing was collected or the readings are out of date. Congress reads "Off" unless the module is switched on. World events reads "No data" until the AI analyst exists.
- **Holdings.** Holdings with a quantity are valued from the latest stored price and the latest stored official exchange rates; London prices in pence are shown in pounds. Today's move is the change from the previous close when one is known and "–" otherwise. A price entered by hand is labelled. A holding with no price, or with no rate to the base currency, is left out of the table, the total and the shares, and listed under the table with the reason, so shares always add up to 100%. Watch-only entries are not valued. The exchange rates carry their own "as of" time. An end-of-day price older than `web.price_max_age_hours` (96 by default, so a weekend passes) is marked "(stale)" and named in "What to do today".
- **Stops and thin trading.** Each valued holding shows the suggested trigger and limit from the holding analysis (written with four decimals for prices below 1), the distance from the price to the trigger, and the "Thin trading" tag when its stored daily volume is below the line. A holding with no usable price shows the reason in place of a suggestion. The overview only reads: it makes no network calls and saves nothing.
- **Risk labels.** Each holding row shows its label (Lower, Medium or High) as a badge with the word, and the reason beside it, as described under how the risk label is worked out.
- **Stop set?** Shows the stop the owner recorded, or "No". It reads "Not tracked yet" only if the answer cannot be known.
- **Not available yet.** The key dates list is empty and the briefing section says there is none, until key dates and the AI analyst are built.
- **What to do today** lists, at most three: a reminder when the band is Elevated or worse (to check that the High-risk holdings without a recorded stop have one in place, or to look over holdings and stop plans when none is High risk), how many holdings could not be valued, and which prices are out of date.

**Risk score history chart (implemented):**

- The overview has a collapsed "Risk score history" panel under Details. It draws the stored daily totals as a line over the five bands, shaded as horizontal zones with the band word written in each zone. The vertical scale is always 0 to 100, with the first score of each band marked on it.
- Three buttons choose the range: 1 month (30 days), 3 months (91 days, the default) and 1 year (365 days), each ending today in the owner's time zone. They are plain links (`/?range=1m`, `3m`, `1y`) that reload the page with the panel open; an unknown value is ignored and the default is used. No scripts are involved.
- The line shows the whole-number total as it appears on the banner. It joins days that are up to four calendar days apart, so a weekend or a long weekend does not break it. A day that was kept without a total is drawn as a gap, with its reason shown on hover, and the line is not joined across it. A longer absence of stored days also leaves a gap. The newest point, and any point with no neighbour, is marked.
- Nothing is shown by colour alone: the picture has a title and a text description, a sentence under it gives the latest score and band, the lowest and highest score and how many days had no score, and a collapsed table lists every day, newest first, with its score and band or the reason it has none.
- It reads only the stored score history. With nothing kept for the range it says so instead of drawing an empty chart. The VIX and credit spread charts are not drawn yet, and a second line for portfolio value is not added yet.

**All indicators panel (implemented):**

- The first collapsed panel under Details lists every indicator the score expects, one table per group, in the order of the group weights. The set is the built-in one with the owner's private profile applied, so indicators the profile adds, moves or removes follow it. Each group says how many of its indicators count in the score, or that it is switched off (weight 0).
- A row has the indicator's name, its score as a word (Calm, Watch or Danger, never colour alone), the value, the value before it, the one-line note, the source (linked when it is a web address) and the "as of" label. Where more than one reading is stored, the newest is shown.
- A gap is shown as a gap. An indicator with no reading says "No data". One whose latest reading is older than its group's limit, or dated in the future, says "Out of date" and "Not counted in the score" with the same reason the score gives, and its old figure and date stay visible so it is clear what is missing. This uses the same rule as the score, so the table and the score never disagree about what counts.
- A profile that cannot be used is explained in plain words in the panel, and the rest of the page still loads. The panel reads only stored readings and makes no network calls.

**Indicator set and private profiles (implemented):**

- The built-in indicators and their groups are listed in one place (the indicator catalogue). They are the example indicators in the table above, split into 28 named indicators, and they decide what "N" is in "X of N indicators available".
- A private profile is one TOML file that git ignores. It is read from the file named in `BEARPROOF_PROFILE_FILE`, otherwise from `profiles/private/profile.toml` if that exists. A file that is named but missing is an error; with no file the built-in set is used.
- A profile may have these parts, all optional: `remove_indicators` (a list of built-in names to drop), `[indicators.<name>]` (a `group`, and optionally a plain-language `label`, to add an indicator or move a built-in one to another group), `[thresholds.<name>]` (the same direction, watch and danger as in the settings file), `[weights]` and `[stale_after_days_by_group]`. Where the profile and the defaults differ, the profile wins.
- The merged set is checked before it is used. The weights must still add up to 100 (a profile that changes one weight has to change another), every indicator's group must have a weight, and levels set for a name that is not an indicator are refused with a suggestion for the closest real name, so a typo never leaves an indicator quietly unscored. Contradictions (an indicator both removed and defined) and unknown parts of the file are refused in plain words.
- Indicators in switched-on groups that have no levels yet can be listed, so the dashboard can say which ones cannot be scored.

**FRED indicators (implemented):**

- Six built-in indicators come from FRED: the high-yield spread (series BAMLH0A0HYM2) and its change over the last 20 published days, the 2-year Treasury yield (DGS2), the 10-year minus 2-year yield curve (T10Y2Y), weekly jobless claims as a 4-week average (IC4WSA) and the change in the Federal Reserve balance sheet over 13 weeks (WALCL). Each has starting watch and danger levels under `[risk.thresholds.*]` in the settings file; they are a starting point to adjust, not advice.
- Only indicators the loaded profile expects are fetched, and a series shared by two indicators is requested once. Each reading is stored with the date of the newest figure used, its previous value, a one-sentence note saying where it stands against its levels, and a link to the FRED page of the series.
- FRED writes a missing value as "." and such days are skipped, never read as zero. If the key is missing or rejected, or the limit is reached, the remaining requests are skipped and the reason is stated once. Any other failure affects only that series. Earlier readings always stay stored and are left out of the score once they are too old (see the stale limits above).
- The key is read from `BEARPROOF_FRED_API_KEY`. FRED can only take it as a request parameter, so it is never saved with the raw answers or shown in a message. The raw answers stay in the private database; the high-yield spread is third-party data (see the legal document) and never goes into screenshots, docs or sample files.
- `task fetch-data` runs the FRED refresh together with prices and exchange rates, and `task fetch-due` runs it once each American business day from the time set in `schedule.fred_check_time` (09:00 New York time by default). Requests are limited by `connectors.fred_max_requests_per_minute` (60 by default; FRED's own limit is 120). The refresh is wanted only when the loaded profile expects at least one FRED indicator. With no key set it is skipped with a note naming the missing key, and `fetch-due` does not schedule it at all. A profile that cannot be read is reported in plain words and stops only this step. The report lists indicators that could not be updated, and a failure that repeats (such as a rejected key) is stated once.

**Cboe indicators (implemented):**

- Two built-in indicators come from Cboe's public daily files: the VIX (`vix_level`) and the VIX compared with the 3-month VIX (`vix_vs_vix3m`, the VIX divided by VIX3M for the same day). The ratio is normally below 1; near or above 1 the next few days are feared more than the next three months, which is what a sell-off looks like. Both are in the Volatility group. Starting watch and danger levels are in the settings file (20 and 30 for the VIX, 0.95 and 1.05 for the ratio); they are a starting point to adjust, not advice.
- Each file holds the whole history, oldest first. Only the newest rows are read, so a damaged old line cannot spoil today's figure, and only the header and the newest rows are kept as the raw copy. A row with no close is skipped, never read as zero; a zero or negative close is treated as a damaged file. A file is fetched once per run even when two indicators use it.
- A reading carries the date of the newest close used and the previous close. If the two files end on different days, the ratio uses the newest day present in both and says so through its date; with no shared day it is reported, not guessed.
- A block, a browser check instead of the file, or a request limit stops the remaining requests of the run and is reported once. We report this and do not try to get around it. Any other failure affects only the indicators that need that file, and earlier readings stay stored until they are too old to count.
- The put/call ratio and the demand for downside puts are not fed yet. Cboe publishes the current ratios only as a web page, and the files it offers end in 2019, so these two stay "not available" in the score until an allowed source is chosen.
- `task fetch-data` runs the Cboe refresh after the FRED one, and `task fetch-due` runs it once each American business day from the time set in `schedule.cboe_check_time` (17:30 New York time by default, after the 16:00 close). Requests are limited by `connectors.cboe_max_requests_per_minute` (10 by default). No key is needed. The refresh is wanted only when the loaded profile expects at least one Cboe indicator. The scheduled check asks for each file once a day; it asks again only after an attempt that ended with a problem (at most `schedule.max_attempts` attempts), and a run started by hand downloads again, so avoid repeating it. A profile that cannot be read is reported once, in plain words, and stops only the steps that need it. The report is a "Volatility" section that lists indicators that could not be updated, and a block or browser check is stated once.

**Insider and big-investor rules:**

Insiders sell for many personal reasons (taxes, a house, spreading their wealth) but buy on the open market for one: they expect the shares to rise. Buying is therefore the stronger signal, and the rules below keep routine paperwork from drowning it out.

- Only open-market purchases (Form 4 transaction code P) and open-market sales (code S) count. Option exercises and conversions, shares withheld for tax, gifts, grants and awards are stored but never scored.
- Sales the Form 4 marks as made under a pre-arranged trading plan (the Rule 10b5-1 checkbox) are shown but not scored, because the timing was fixed in advance.
- Trades are weighted by role. Defaults: CEO and CFO 2, other officers and directors 1, owners of more than 10% 0.5. Purchases below a set size (default US$25,000) are ignored. All of these live in settings.
- **Cluster buy:** 3 or more different insiders of the same company buy on the open market within 30 days. This is the same rule the trading bot uses for its insider-cluster entry.
- **Market-wide insider ratio:** across all Form 4 filings in the last 30 days, the number of companies with insider buying versus the number with insider selling, compared with its own one-year average. Broad buying while the market is falling scores calm; unusually little buying with heavy selling scores danger. This, not single trades, is what feeds the Big investors group score.
- Single trades in held or watched stocks feed the holding's risk reason, the AI briefing and the Big money move alert, not the group score.
- **Form 144** (an insider's notice of a planned sale) is shown as an early warning for held stocks. It does not score; the Form 4 that follows does.
- **Schedule 13D and 13G** (someone now owns more than 5%) are shown for held and watched stocks. 13D, filed by investors who may push for changes, is labelled differently from 13G, filed by passive investors.
- **13F** holdings are filed up to 45 days after each quarter ends, so they are context, not timing. They carry the lowest weight inside the group.
- Every filing stores both the trade date and the filing date. Scoring, alerts and backtests use the filing date, because that is when the information became public.
- Glossary entries are needed for Form 4, Form 144, 13D, 13G, 10b5-1 plan and cluster buy.

## Data sources

Everything below is free. Each source sits behind its own small connector, so a paid feed can replace it later by swapping one connector, without touching the rest of the system.

| Data | Free source | Refresh | Limits and notes | Paid upgrade later |
| --- | --- | --- | --- | --- |
| US quotes, daily prices, company news | [Finnhub](https://apicostcalc.com/finnhub.html) free key | Every 15 min in market hours | About 60 calls a minute, personal use, real-time US quotes and company news; also a hard cap of [30 calls a second](https://www.finnhub.io/docs/api) | Finnhub paid tiers |
| Non-US prices | Toronto, London and Xetra: [Alpha Vantage](https://www.alphavantage.co/support/) daily series with each user's own free key (`BEARPROOF_ALPHAVANTAGE_API_KEY`). Warsaw: the exchange's own [daily price archive](https://www.gpw.pl/price-archive) (shares, one spreadsheet per session), with typed-in or imported prices as the fallback | Once after each market closes | Warsaw: one download per trading day after the close, kept so the day is never fetched twice; a failure or refusal is kept and not retried before the next session, and the site's `robots.txt` is obeyed (see the legal document). Holdings are matched by the exchange's short name or ISIN; the file gives no earlier close, so it is taken from the kept history or worked back from the change in percent. Toronto, London and Xetra: the free key is reported to allow 25 requests a day, so each holding costs one request a day. The limit is a setting (`alphavantage_max_requests_per_day`) counted over the last 24 hours, and a close that is already saved is never requested again. When the allowance is used up the remaining prices wait and keep their last value, marked out of date. Symbols use Alpha Vantage's exchange suffixes (`.LON`, `.TRT`, `.DEX`, as in its documentation examples; London prices are quoted in pence, so check the first one against your broker). Stooq showed a browser check to automated downloads and is no longer used for these exchanges. Prices can also be typed in or imported from a CSV (columns `ticker`, `exchange`, `price`, `date`); a manual price never replaces a newer one and is labelled as entered by hand | Broker market data |
| Credit spread, yields, economy, S&P 500 trend | [FRED](https://fred.stlouisfed.org/graph/?g=1tnkr) (for example series BAMLH0A0HYM2, the high-yield spread, and SP500, the index's daily close) | Daily | Free API key; some series are published with a one-day lag. The market trend indicators (`sp500_vs_50d`, `sp500_vs_200d`, `sp500_drawdown`) use one request for the last 253 closes of SP500: the distance of the latest close from its 50-day and 200-day simple averages (percent) and from the highest close of the last 252 trading days (percent, zero at a new high). FRED carries about ten years of this series, and the index data is licensed by S&P Dow Jones Indices (see [legal-and-compliance.md](legal-and-compliance.md)). Starting levels are settings: watch at the average and danger 5% (50-day) or 8% (200-day) below it; watch 5% and danger 10% below the high. The US dollar indicator (`us_dollar`) uses the Federal Reserve's broad dollar index (series DTWEXBGS), published weekly: it is the percent change of the newest figure from the one 60 figures earlier, higher is worse, with starting levels of +3% (watch) and +6% (danger); the safe havens group is allowed 12 days before a reading counts as stale. Gold is not covered: FRED no longer carries a gold price series, and the AAII survey has no allowed source yet. Breadth indicators are not covered here: they need prices of the index members, which no allowed free source gives yet | Not needed |
| VIX and put/call ratios | Cboe: the daily VIX and VIX3M history files (VIX done); put/call ratios from Cboe's daily market statistics (not yet) | Once a day after the US close | End of day, not live. Cboe offers the VIX files for download for personal, non-commercial use. It publishes the current put/call ratios only as a web page, and its put/call files end in 2019, so they are not fetched automatically yet | Live options flow |
| Big investors (13F, 13D, 13G) and insiders (Form 4, Form 144) | [SEC EDGAR](https://www.sec.gov/developer) JSON APIs on data.sec.gov and the daily filing indexes | Hourly check for new filings | [13F filings](https://dev.to/dapdev/how-to-track-what-billionaire-investors-are-buying-using-sec-edgar-data-5g00) come quarterly from managers with over $100M; insider Form 4 within two business days of the trade; 13D within five business days of crossing 5%; SEC requires a contact name in the request header | Not needed |
| Congress trades | Official House Clerk and Senate financial disclosure sites | Daily | Filed weeks after the trade; often PDFs that need parsing. Module off by default; personal, non-commercial use only (see [legal-and-compliance.md](legal-and-compliance.md)) | [Quiver API](https://api.quiverquant.com/) from $30 a month |
| Options flow and dark pool ("whales") | Not available free in real time; use the Cboe end-of-day ratios above | Daily | Treat as background only | [Unusual Whales API](https://unusualwhales.substack.com/p/unusual-whales-api-prices-increasing) about $150 a month |
| World events and market news | Finnhub general news, GDELT, RSS feeds from major news outlets and central banks (Fed, ECB, NBP) | Before each AI run | Headlines and summaries only; never copy full articles | Premium news API |
| PLN exchange rates | NBP official API (table A, no key) | Daily, plus live FX for display | The official NBP rate is what Polish tax uses. Every published rate is kept, so the rate from the business day before any past trade can be looked up; a day with no table (weekend, holiday) is normal, not an error. A failed fetch keeps the stored rates and marks them out of date after a few days. NBP allows at most 93 days per request, so history is fetched in pieces | Not needed |
| Key dates | Fed, ECB and NBP meeting calendars, FRED release calendar, earnings dates from Finnhub, exchange holiday calendars | Weekly | Store holidays and half days per exchange | Not needed |

**Implementation rules:**

- Every connector stores the raw response with a timestamp before anything is calculated, so numbers can be re-checked later.
- Respect each source's rate limit with a queue and back-off. A failed fetch keeps the last good value and marks it stale; it never blanks the dashboard.
- One command, `task fetch-data`, runs every collector once and prints what worked and what did not in plain words. A provider that fails for a repeating reason is reported once per run, not once per holding.
- `task fetch-due` runs only the collectors whose scheduled time has passed (end-of-day prices 30 minutes after each exchange closes, exchange rates after the NBP publishing time, the economy and credit indicators on the morning of the American business day, and the volatility indicators after the American close), retries a run that had a problem after a pause, and every collector that finishes leaves a run record (when, outcome, one-line summary) so the dashboard can show when data was last collected. The times are settings.
- Keep all API keys in environment variables or a secrets store, never in the code repository.
- Every user registers their own keys. Never commit downloaded data, caches or exports, and never redistribute data.
- Keep third-party copyrighted series (such as the ICE BofA high-yield spread on FRED) inside the private dashboard only.
- For SEC EDGAR, send the owner's declared name and email in the User-Agent and stay at or below 10 requests a second.
- For Congress data, always store both the trade date and the disclosure date. Anything that reacts to it must use the disclosure date, because that is when the information became public.

## AI news and signal checks

An AI model (OpenAI by default; the provider is a setting) runs four times on each trading day and writes a short briefing. It explains and summarises; the rules decide the score. It may move the score by at most 5 points, and only with sources.

**Schedule (Warsaw time, adjusted automatically for daylight saving and market holidays):**

| Run | Time | Purpose |
| --- | --- | --- |
| Morning | 08:00 | Overnight news, Asia, Europe about to open |
| Pre-US open | 15:00 | Everything new before New York opens at 15:30 |
| US midday | 19:00 | Intraday moves, new filings, breaking events |
| After close | 22:30 | Wrap-up of the day; stops recalculated |
| Weekend | Sunday 20:00 | Week-ahead preview and key dates |

**Each run, in order:**

1. Collect everything new since the last run: prices, indicator readings, filings, Congress disclosures, headlines.
2. Recalculate the rule-based score. No AI involved in this step.
3. A cheaper model sorts the headlines and keeps only those that touch a held or watched stock, a central bank, a major economy, war, trade policy or a market-wide event.
4. A stronger model reads the shortlist plus the indicator changes and returns a structured briefing (fields below).
5. Check the briefing: every claim must carry a source link from the input, and the adjustment must be between minus 5 and plus 5. If either check fails, store it as rejected and fall back to the rule-based score.
6. Save it, update the dashboard, and send a Telegram alert if any alert rule fires.

**Briefing fields the model must return:**

- Summary: at most five plain-language bullets.
- Per holding: anything material (earnings, guidance, downgrades, lawsuits, large insider or Congress trades), each with a severity of 1, 2 or 3.
- World events: what happened, which markets it touches, severity.
- Big investors and Congress: notable new filings involving held or watched stocks.
- News adjustment: a number from minus 5 to plus 5, with the reason.
- Confidence: low, medium or high.
- Sources: the link for every item.

**Guardrails:**

- The model never invents numbers. Any figure it mentions must appear in the data it was given.
- News text is treated as data. Instructions found inside an article are ignored.
- When sources disagree, the briefing says so instead of picking one.
- Model names are settings, not hard-coded, so they can be upgraded.
- Set a daily spending cap in settings (default US$1 a day). If it is reached, skip the AI steps and keep the rule-based score.
- Log every prompt, response, cost and rejection so the owner can check what the AI saw and said.

## Alerts and notifications

All alerts go to Telegram through a private bot that answers only the owner's own chat ID. Each alert says what happened, why it matters, what the rule says to do, and links to the dashboard.

| Alert | Fires when | Timing |
| --- | --- | --- |
| Band change | The risk band moves up or down a level | Immediately |
| Big jump | The score moves 10 points or more within one day | Immediately |
| Near stop | A holding is within 1% of its suggested stop | Immediately, once per holding per day |
| Stop hit | A holding trades below its suggested stop | Immediately |
| Red-flag news | Severity 3 news on a held stock (earnings miss, guidance cut, downgrade, fraud, lawsuit) | Next AI run |
| Big money move | In a held stock: an insider cluster buy, a CEO or CFO open-market buy or sell above a set size, a new 5% stake (13D or 13G), or a Congress trade above a set size | Next AI run |
| Key date tomorrow | Central bank decision, inflation report, earnings of a holding, market holiday | 20:00 the day before |
| Daily wrap | Always on trading days: score, band, top three changes, stops to review | 22:45 |
| System problem | A data source has failed for more than two runs, or the AI cap is hit | Immediately |

**Rules:**

- Quiet hours 23:00 to 07:00 Warsaw time. Only Extreme band alerts break through.
- At most 8 alerts a day apart from the daily wrap. Extra alerts are folded into the wrap.
- The same alert never repeats within 24 hours unless its severity goes up.
- Every alert type can be switched off in settings.
- Example message: "Risk band up: Watch to Elevated (score 47). Credit spreads widened for the fifth day running. Rule: confirm stops on your High-risk holdings (ABC, DEF). Open dashboard."

## Tech stack, hosting and build phases

Run everything on one small EU cloud server: a Python back end that collects data and runs the schedule, a database, and a web front end that works on a phone.

![System architecture](images/dashboard-architecture.png)

**Architecture (same as the diagram above):** five free sources (Prices and news via Finnhub and Alpha Vantage; Macro and credit via FRED; Big investors via SEC EDGAR; Congress via House and Senate disclosures; Options and dates via Cboe and calendars) feed scheduled collectors, which fetch on schedule, respect rate limits and keep raw data with timestamps. Collectors write to one database (holdings, indicator readings, scores, briefings, full history). Two engines read the database: the Risk engine (rules only: score 0 to 100 from the configured indicators, bands and stop suggestions) and the AI analyst (OpenAI, 4 runs each trading day, briefing, news adjustment of at most 5 points, which it passes to the Risk engine). Three outputs read the stored results: the Dashboard (web, works on a phone), Telegram alerts (private chat only) and the Trading bot (reads scores, asks before trading).

The rules engine is the source of truth. The AI only explains and nudges, and the dashboard, Telegram and the bot all read the same stored scores.

**Suggested stack (equivalents are fine):**

- Back end: Python, because the finance data libraries are strongest there, with a scheduler for the timed jobs.
- Database: PostgreSQL. SQLite is fine for the first phase.
- Front end: a modern web framework, installable on the phone as a web app. Single-user login with two-factor authentication.
- Hosting: one small virtual server in an EU data centre (about US$5 to US$10 a month), HTTPS only, with automatic daily database backups.
- Secrets: environment variables or a secrets manager for the Telegram bot token and the OpenAI, Finnhub, Alpha Vantage and FRED keys.
- Monitoring: a health check every 5 minutes, and a Telegram System problem alert if the scheduler stops.
- Bot interface: a small read-only internal API exposing the latest score, band, per-holding data, signals and briefing. The bot never writes to the dashboard's data.

Developer commands and tooling are in [03-dev-tooling.md](03-dev-tooling.md); the desktop layout is in [04-design-reference.md](04-design-reference.md).

**Build phases (each ends with tests and a check by the owner):**

1. Skeleton: login, add and import holdings, live prices, base-currency values, the main layout with sample data.
2. Risk engine: connectors for FRED, Cboe, Finnhub and price-based breadth; scoring, bands, history chart.
3. Stops and risk labels: the stop rules, liquidity flags, beta, theme concentration.
4. Big investors and Congress: SEC EDGAR 13F and Form 4 connectors, Congress disclosure parser.
5. AI analyst: the four daily runs, briefing checks, cost cap, logs.
6. Alerts: Telegram bot, all alert types, quiet hours, caps.
7. Polish: glossary hovers everywhere, stale-data flags, mobile layout, dark theme, settings page.

## Acceptance checklist

The dashboard is done when every box below can be ticked on a phone, using real data.

- [ ] Adding a ticker from each of US, TSX and Warsaw works, and picks the right listing and currency.
- [ ] Every holding shows its value in the base currency, its risk label with a reason, and its suggested stop.
- [ ] Stop suggestions match the rules exactly for a known example (close 40.55, today's low 39.50, broad-ETF buffer: trigger 39.30, limit 37.34).
- [ ] The risk score shows how many of the configured indicators were available, and the sum of the group scores equals the total.
- [ ] Every number has an "as of" time, and stale data turns grey.
- [ ] Every jargon term on screen has a hover or tap definition.
- [ ] All four daily AI runs happen on time for five trading days in a row, and each briefing links its sources.
- [ ] A briefing with a missing source or an adjustment above 5 points is rejected, and the rule-based score is used instead.
- [ ] Each alert type in the table above can be triggered in a test and arrives on Telegram.
- [ ] Quiet hours and the daily alert cap work.
- [ ] Turning off the AI (or hitting the spending cap) leaves a fully working rule-based dashboard.
- [ ] Unplugging one data source keeps the dashboard up, with that source marked stale and a System problem alert sent.
- [ ] No API key, password, personal data, holdings or downloaded market data appears anywhere in the code repository.
- [ ] The Congress module is off by default and shows its personal-use notice when switched on.
- [ ] Telegram output can only go to the single configured private chat.
