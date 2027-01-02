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
| `fetch-due` | Run only the collectors whose scheduled time has passed | Safe to start every few minutes; does nothing when nothing is due |
| `score-now` | Recalculate the risk score from stored data and print a plain summary | Never fetches or trades. Keeps the day in the local score history; add `--dry-run` to only print |
| `import-holdings` | Read a CSV of holdings (with optional theme tags) | `task import-holdings -- FILE.csv`. Shows what it would do; add `--save` to keep it |
| `import-prices` | Read a CSV of end-of-day prices typed in by hand | Same use. A price never replaces a newer one |
| `import-stops` | Record the stops you have set at your broker from a CSV | Same use. Records only what you tell it; never places or changes an order |
| `create-login` | Create the dashboard login: a password and an authenticator app | Run on the host machine only. Add `--replace` to reset it |
| `unlock-login` | End a sign-in pause caused by repeated wrong passwords | |
| `dashboard` | Start the web dashboard | Listens on this machine only; put an HTTPS proxy in front |
| `backtest` | Run the backtester over a given date range | Needs a longer timeout |
| `paper-run` | Run the bot against the paper broker adapter for one cycle | Paper only, by design |
| `tax-export-sample` | Produce a tax export from synthetic test trades | Never real data |

**What `fetch-data` does today:** it reads your holdings, fetches a price for each one (Finnhub for US stocks when `BEARPROOF_FINNHUB_API_KEY` is set, Alpha Vantage for Toronto, London and Xetra when `BEARPROOF_ALPHAVANTAGE_API_KEY` is set, otherwise the price is typed in by hand; Warsaw shares come from the Warsaw Stock Exchange's own daily price archive, see below), then fetches the official NBP exchange rates, then refreshes the economy and credit indicators from FRED (the ones your indicator profile expects, when `BEARPROOF_FRED_API_KEY` is set) and the volatility indicators from Cboe (no key needed), and prints a short plain-language report. Keys are read from your `.env` file and are never printed. Each provider has its own request limit from `settings.toml`. The free Alpha Vantage key allows about 25 requests a day: each holding uses one, a close that is already saved is not requested again, and once the daily allowance is used up the remaining prices wait until it frees up. For Warsaw, one spreadsheet of the whole session is downloaded after the close (17:00 Warsaw time plus the usual delay) and only if that day is not already kept: a holding added later the same day is priced from what was kept, and a download that fails or is refused is not tried again until the next session, with the reason in the report. Holdings are matched by the exchange's short name (for example `11BIT`) or by ISIN, so a holding whose ticker is not that name is reported and can be priced by hand. A provider that is blocked, limits requests or rejects the key is reported once, and the last good prices stay in place, marked out of date. The exit code is 0 when the run finished (even with provider problems, which are in the report) and 1 when it could not run or a step failed unexpectedly. Collectors for later phases are added to the same task as they are built.

**Scheduling:** `task fetch-due` (the same program with `--if-due`) is the scheduled version. Start it every 10 minutes from cron or a systemd timer and it decides for itself what to do:

- End-of-day prices for each exchange you hold something on, 30 minutes after that exchange closes (in the exchange's own time zone, so daylight saving is followed). Weekends are skipped.
- The official exchange rates, from 13:00 Warsaw time on each Polish business day (the National Bank of Poland publishes around midday).
- The economy and credit indicators from FRED, from 09:00 New York time on each American business day (`schedule.fred_check_time`), because FRED publishes its series with up to a one-day lag. This is scheduled only when a FRED key is set and your profile expects a FRED indicator; without a key, run `task fetch-data` to see the note about it.
- The volatility indicators (VIX and VIX3M) from Cboe, from 17:30 New York time on each American business day (`schedule.cboe_check_time`), after the close. No key is needed; this is scheduled when your profile expects a Cboe indicator. Cboe's files are asked for once per scheduled day, so avoid running `task fetch-data` by hand many times a day.
- The risk score is not a scheduled time of its own. After any run that refreshed the FRED or Cboe indicators (by hand or scheduled), the score of the day is worked out from the stored readings and kept in the score history, so it follows each of those two checks and the day is simply updated. It leaves its own run record ("Risk score") and a "Risk score" section in the report. A score with too little data counts as a problem in the run record (the day is kept as a gap, with the reason), not as a failure.
- A run that finished with a problem is tried again after 60 minutes, at most 3 attempts for one scheduled time. The next scheduled time starts fresh. A computer that was switched off runs the latest missed time once, because each run fetches whatever is newest.
- Exchange holidays and half days are not modelled yet. A run on a closed day just finds the last close.
- Do not let two runs overlap (for example, start the job with `flock` on Linux).

All of these values are in the `[schedule]` section of the settings file. Each finished collector writes a run record to the database (when it ran, whether everything updated, and a one-line summary), which is what the dashboard will use for its "last collected" labels. When nothing is due, `fetch-due` prints the latest run of each collector. Prices during market hours (every 15 minutes) are not scheduled yet.

Example cron line, running from the project folder:

```
*/10 * * * * cd /path/to/bearproof && task fetch-due >> logs/fetch.log 2>&1
```

**What `score-now` does:** it takes the readings already stored by the collectors, applies your indicator profile, works out today's risk score, keeps the day in the score history (the day is the date in your time zone) and prints a summary in plain words: the score and band, the change since the last day that had a score, how many indicators were available, the points of each group, what was left out and why, and which indicators have no watch and danger levels yet. Run `task score-now -- --dry-run` to look without keeping anything. It makes no network calls. Run `task fetch-data` first if the readings are old.

**Importing from a CSV file:** `task import-holdings`, `task import-prices` and `task import-stops` read a spreadsheet you saved as CSV (UTF-8) and put it after `--`, with the path counted from the project folder, for example `task import-holdings -- my-holdings.csv`. The first row names the columns, in any order:

- Holdings: `ticker`, `exchange`, `quantity`, `avg_cost`, `purchase_date`, `notes`, `themes`. A blank quantity means watch only; tags in `themes` are separated by semicolons.
- Prices: `ticker`, `exchange`, `price`, `date`, `previous_close`. London prices are in pence, as on the exchange. A blank date means today; a date in the future is refused.
- Stops: `ticker`, `exchange`, `trigger`, `limit`, `date`, `set`. London stops are in pounds, as on the overview. A blank limit means a stop market order; `set` is `no` to remove a recorded stop.

The exchange can be left out when the ticker has a suffix such as `ABC.TO`. Without `--save`, a command only prints what it would do: the rows that are fine and, by line number, each row that would be skipped and why. The preview runs the same code on a temporary copy of the database, so a row it accepts is a row `--save` keeps, and it changes nothing. With `--save`, the good rows are kept and the rest are listed. A holding already in your list is skipped, not overwritten. A file that cannot be read, is not text, is larger than 2 MB or lacks a needed column stops the command with an explanation. The date is checked against today in your time zone (`general.timezone`). These commands never fetch anything and never place or change an order at your broker. CSV files are ignored by git (`*.csv`), but they hold your own figures, so keep them outside any shared folder.

**Signing in:** the dashboard has one owner and no sign-up page. On the machine that runs it, run `task create-login`. You type a password (at least 12 characters, not echoed), and the task shows an authenticator setup key and eight recovery codes once, on the terminal. Add the key to an authenticator app, and keep the recovery codes away from the server. Then `task dashboard` starts the app on `127.0.0.1:8000`.

- Signing in takes two steps: the password, then the 6-digit code from the app (or a recovery code, each of which works once). A code cannot be used twice.
- After 5 wrong passwords or codes in a row, sign-in pauses for 15 minutes, and the right password does not help during the pause. If someone else's guesses lock you out, `task unlock-login` ends the pause. `task create-login --replace` resets everything: the old password, app key and recovery codes stop working and every session ends.
- A sign-in lasts at most 24 hours and ends after 2 hours without activity. Signing out ends it at once.
- Cookies are random values, held in the database only as hashes, and sent only over HTTPS (`__Host-` names, HttpOnly). The app refuses to listen beyond this machine if secure cookies are switched off. To try it on your own computer over plain http, set `secure_cookies = false` under `[web]` in your settings file.
- Behind a reverse proxy, pass the original `Host` header on (for example `proxy_set_header Host $host;` in nginx). Form posts are accepted only when the browser's `Origin` matches that host.
- The database holds the authenticator key, so protect the database file and its backups like the `.env` file. All limits are in the `[web]` section of the settings file.

**The Holdings page:** the second item of the menu at the bottom of every signed-in page. It adds a holding, and for each holding changes its quantity, cost, purchase date and note, its theme tags, its recorded stop and its end-of-day price, with the same checks as the CSV commands above (London prices are typed in pence, London stops in pounds, and the form says which). A refused entry shows the reason in plain words and keeps everything as it was. Recording a stop only notes what you set at your broker. "Delete this holding" opens a page that asks you to confirm; deleting removes the holding, its theme tags and its recorded stop, keeps the change in the history log and changes nothing at your broker. "Bring in a CSV" takes the same three kinds of CSV text as the import commands, pasted into a box (up to 2 MB): it shows the rows that are fine and the rows that would be skipped, keeps nothing, and a "Save these rows" button then saves exactly the text that was shown, with the same rules as `--save`. Nothing on this page places, changes or cancels an order.

**The overview page:** after signing in, the overview shows the layout from the dashboard spec: the risk banner, what to do today, the holdings table (largest first, at most seven rows), the next three key dates, six signal tiles, the latest briefing and collapsed Details panels. It is built from the stored data on every visit (see the dashboard spec for what feeds each part) and fetches nothing itself. With nothing stored yet it says so in plain words: "No score yet", "No holdings yet", signal tiles reading "No data". Each number carries an "as of" label that gains the word "(stale)" when it is older than its refresh interval. Jargon terms have a dotted underline; hover, tap or focus one to read its definition from the shared glossary. This works without scripts, so the strict content policy stays unchanged. The base currency and the Congress switch come from your settings; with Congress switched on, the personal-use notice appears under the signal tiles.

**Tasks that must never exist:** anything that places, modifies or cancels live orders; anything that prints secrets or the `.env` file; anything that publishes data, scores or signals anywhere.

## Read-only MCP server for the dashboard (later phase)

After dashboard phase 6, add an optional local MCP server so the owner can ask an AI assistant questions such as "what is my risk score and why?".

- Off by default; local stdio transport only; never exposed to the network.
- Read-only tools only: current score and band, band history, holdings summary with risk labels and stop levels, latest briefing with sources, recent alerts.
- No tools that write, trade, change settings or reveal keys or account numbers.
- Every call is logged.

## Continuous integration

Run on every pull request: `test`, `lint`, `check-secrets`, `check-licences` and `check-data`. In the GitHub repository settings, also turn on secret scanning with push protection and Dependabot alerts.
