# Security policy

## Reporting a vulnerability

Please report security problems privately through GitHub's **Report a vulnerability** button on this repository's Security tab. Do not open a public issue, and never include real API keys, account numbers or personal data in a report.

You should get a first reply within 7 days. Please give the maintainers reasonable time to fix the problem before disclosing it publicly.

## In scope

- Any way to place, modify or cancel an order without the owner's approval.
- Any way to bypass hard caps, the kill switch or the trading time window.
- Leaks of keys, tokens, account data or holdings through logs, errors, the dashboard or the MCP server.
- Any way for someone other than the owner to read the dashboard or control the Telegram bot.
- Dependency vulnerabilities that affect the above.

## Supported versions

Until version 1.0, only the latest release and the main branch receive fixes.

## Hardening checklist for self-hosters

- Keep keys in `.env` or a secrets manager, never in the repo, and rotate them every 90 days.
- Give broker API keys trading and read rights only, never withdrawals, and restrict them to your server's IP address where the broker allows it.
- Serve the dashboard over HTTPS only, behind its login with two-factor authentication. Keep `web.host` on `127.0.0.1` and let a reverse proxy face the internet.
- Treat the database file and its backups as secret: they hold the authenticator key for the login.
- Keep the MCP server off unless you use it, and never expose it to the network.
- Apply updates promptly.
