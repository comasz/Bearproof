"""The "Concentration by theme" panel: how much of the portfolio sits under each theme tag."""

from __future__ import annotations

from html import escape

from bearproof.risk.concentration import ThemeConcentration
from bearproof.web.terms import mark_terms

OVERLAP_NOTE = (
    "A holding with several tags counts in full under each of them, so the shares can add up "
    "to more than 100%."
)


def render_concentration(concentration: ThemeConcentration | None, base_currency: str) -> str:
    """The panel's inside: a plain sentence per fact and a table, never colour alone."""
    if concentration is None:
        return (
            '<p class="muted">How much of your portfolio sits in each theme. Nothing to show '
            "yet: this fills in as holdings are valued and tagged.</p>"
        )
    if concentration.total <= 0:
        return (
            '<p class="muted">No holding could be valued yet, so there is no share to show. '
            "Add prices first; then theme tags can be compared.</p>"
        )
    if not concentration.themes:
        return (
            "<p>None of your holdings has a theme tag yet. Add tags such as semiconductors, "
            "defence or broad index in the <code>themes</code> column of your holdings file "
            "to see how your money is spread.</p>"
        )
    parts = [
        f'<p class="muted">{mark_terms("Concentration")} is measured on the value of the '
        f"holdings that could be valued ({concentration.total:,.0f} {escape(base_currency)}).</p>"
    ]
    for warning in concentration.warnings:
        parts.append(f'<p class="notice warn" role="note">{mark_terms(warning)}</p>')
    head = (
        '<tr><th scope="col">Theme</th><th scope="col">Share</th>'
        f'<th scope="col">Value ({escape(base_currency)})</th>'
        '<th scope="col">Holdings</th><th scope="col">Note</th></tr>'
    )
    rows = "".join(
        "<tr>"
        f'<th scope="row">{escape(s.theme)}</th>'
        f'<td class="num">{s.share_percent:,.1f}%</td>'
        f'<td class="num">{s.value:,.0f}</td>'
        f"<td>{escape(', '.join(s.tickers))}</td>"
        f"<td>{'Large share of your portfolio' if s.concentrated else ''}</td>"
        "</tr>"
        for s in concentration.themes
    )
    parts.append(
        f'<div class="scroll"><table>\n<thead>{head}</thead>\n<tbody>{rows}</tbody></table></div>'
    )
    if concentration.untagged:
        parts.append(
            f'<p class="muted">Without a tag: {escape(", ".join(concentration.untagged))} '
            f"({concentration.untagged_share_percent:,.1f}% of the value).</p>"
        )
    if concentration.overlaps:
        parts.append(f'<p class="muted">{escape(OVERLAP_NOTE)}</p>')
    return "\n".join(parts)
