"""The "bring in a CSV" part of the Holdings page: a paste box, a preview and a confirm button.

Looking at a preview keeps nothing. The confirm form carries the very text that was previewed,
so what is saved is what was shown. Every value is escaped. Nothing here fetches data or
touches an order at the broker.
"""

from __future__ import annotations

from html import escape

from bearproof.import_data import HOLDINGS, PRICES, STOPS, ImportReport

_CHOICES = (
    (HOLDINGS, "Holdings: what you own or watch"),
    (PRICES, "End-of-day prices"),
    (STOPS, "Stops you set at your broker"),
)

_COLUMNS = {
    HOLDINGS: "ticker, exchange, quantity, avg_cost, purchase_date, notes, themes",
    PRICES: "ticker, exchange, price, date, previous_close (London prices in pence)",
    STOPS: "ticker, exchange, trigger, limit, date, set (London stops in pounds)",
}


def _attr(value: str) -> str:
    return escape(value, quote=True)


def render_import_form(csrf: str) -> str:
    options = "".join(
        f'<option value="{_attr(code)}">{escape(label)}</option>' for code, label in _CHOICES
    )
    columns = "".join(
        f"<li><strong>{escape(code)}</strong>: {escape(text)}</li>"
        for code, text in _COLUMNS.items()
    )
    return (
        '<section class="card">\n<h2>Bring in a CSV</h2>\n'
        "<p>Paste the rows of a spreadsheet saved as CSV, header row first. You see what would "
        "be saved before anything is kept. A holding already in your list is skipped, and a "
        "price older than the one saved is never used.</p>\n"
        f'<details class="inner"><summary>Columns</summary><ul class="plain">{columns}</ul>'
        '<p class="muted">The exchange can be left out when the ticker has a suffix such as '
        "ABC.TO.</p></details>\n"
        '<form method="post" action="/holdings/import/preview">\n'
        f'<input type="hidden" name="csrf" value="{_attr(csrf)}">\n'
        '<div class="field"><label for="import-kind">What the rows are</label>'
        f'<select id="import-kind" name="kind">{options}</select></div>\n'
        '<div class="field"><label for="import-text">CSV text</label>'
        '<textarea id="import-text" name="text" rows="8" required spellcheck="false" '
        'autocomplete="off"></textarea></div>\n'
        '<button type="submit">Show what would be saved</button>\n</form>\n</section>'
    )


def render_import_result(report: ImportReport, text: str, csrf: str) -> str:
    """A preview (with a confirm button when there is something to keep) or a saved report."""
    body = escape(report.text(web=True))
    if report.saved:
        title = "Import result"
        action = ""
    else:
        title = "Preview: nothing is saved yet"
        action = ""
        if report.fine:
            action = (
                '<form method="post" action="/holdings/import/save">\n'
                f'<input type="hidden" name="csrf" value="{_attr(csrf)}">\n'
                f'<input type="hidden" name="kind" value="{_attr(report.kind)}">\n'
                f'<input type="hidden" name="text" value="{_attr(text)}">\n'
                '<button type="submit">Save these rows</button>\n</form>\n'
            )
    return (
        f'<section class="card">\n<h2>{title}</h2>\n<pre class="report">{body}</pre>\n{action}'
        '<p><a href="/holdings">Back to Holdings</a></p>\n</section>'
    )
