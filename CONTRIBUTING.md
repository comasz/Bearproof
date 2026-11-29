# Contributing

Thanks for helping. Please read this, the [development guide](docs/development.md), the [Code of Conduct](CODE_OF_CONDUCT.md) and [docs/legal-and-compliance.md](docs/legal-and-compliance.md) before opening a pull request.

## Licence of contributions

Everything you contribute is licensed under the project's [Apache License 2.0](LICENSE). You keep your copyright.

## Sign your commits (DCO)

Every commit must carry a Developer Certificate of Origin sign-off. It certifies that you wrote the change, or otherwise have the right to submit it under the project's licence, as set out at [developercertificate.org](https://developercertificate.org). Add it with `git commit -s`, which appends a line like:

`Signed-off-by: Your Name <you@example.com>`

Pull requests with unsigned commits are not merged.

## Welcome

- Bug fixes and tests.
- New data connectors for sources whose terms allow this use.
- New broker adapters that use the broker's official API.
- New tax profiles, clearly marked as informational.
- Clearer wording, glossary entries and translations.

## Declined

- Any feature that publishes or broadcasts signals, scores, briefings or trade proposals (groups, channels, social media, email lists, public pages).
- Any way to place live orders outside the approval flow, including task runner tasks and MCP tools that trade.
- Features for managing other people's money, multiple clients or paid subscriptions.
- Scraping of sites whose terms forbid it, or automation of broker apps and websites.
- Code, styles or assets copied from other projects without a compatible licence and a NOTICE entry.
- Dependencies under GPL or AGPL licences in the application.
- Market data, filings, Congress records, news text or other third-party data committed to the repo.

## Before you open a pull request

- [ ] Commits are signed off (`git commit -s`).
- [ ] `task test`, `task lint`, `task check-secrets`, `task check-licences` and `task check-data` pass.
- [ ] No keys, personal data, real holdings or account numbers anywhere, including tests, screenshots and commit messages.
- [ ] New settings have documented defaults.
- [ ] User-facing text is plain language.

## Reporting security issues

Do not open a public issue. Follow [SECURITY.md](SECURITY.md).
