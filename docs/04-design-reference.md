# Design reference

> Part of Bearproof, licensed under Apache-2.0. Layout described in our own words; no code, styles or assets are taken from other projects.

On a phone, the dashboard is the single-screen view in the dashboard spec. On a desktop it uses a common admin layout: a sidebar, a row of headline numbers, one large chart, and two lists side by side.

## Desktop layout

**Sidebar (left):** Overview, Holdings, Signals, Big investors, Congress (shown only when the module is on), Briefings, Bot proposals, Approval history, Settings, Logs.

**Headline cards (top row, six cards):**

| Card | Shows | Small line under it |
| --- | --- | --- |
| Risk score | Score and band word | Change since yesterday |
| Biggest driver | The group adding the most points | Its one-line plain note |
| Portfolio value | Total in base currency | Change today in % |
| Near a stop | Number of holdings within 1% of their stop | Their tickers |
| Waiting for you | Bot proposals awaiting approval | Time until the oldest expires |
| AI spend today | Spend against the daily cap | Runs completed today |

**Main chart (full width):** risk score history with the five bands as shaded horizontal zones, and range buttons for 1 month, 3 months and 1 year. Optional second line: the base-currency portfolio value.

**Lower left, activity feed:** newest first, each row with a type tag (Briefing, Alert, Proposal, Approved, Rejected, Fill), a one-line summary, and its time.

**Lower right, red flags:** newest first, each row with a severity tag (High, Medium, Low), the holding, a one-line reason and a link to the source.

## Mobile layout

Collapse to the single-screen view: risk banner, what to do today, holdings, next three dates, signal tiles, latest briefing. The sidebar becomes a bottom menu with five items: Overview, Holdings, Proposals, Alerts, Settings.

## Visual rules

- Light and dark themes, a neutral palette and one accent colour.
- Severity colours always come with a word.
- System fonts; numbers in tabular figures so columns line up.
- No third-party logos, no stock photos, no animation beyond simple loading states.
- Glossary terms have a dotted underline and a hover or tap definition.
