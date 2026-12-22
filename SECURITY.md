# Security

PolyWeather is in development and trades on paper by default; live trading is
[not recommended for now](README.md#live-mode). Live mode reads `POLYMARKET_PRIVATE_KEY`
from the environment only; it must never be committed to the repository.

## Reporting a vulnerability

Please use GitHub's private **Report a vulnerability** / Security Advisory flow
for the repository. Do not open a public issue with exploit details or secrets.

Include the affected script or module, the impact, and the smallest safe
reproduction you can provide.

## Secrets and local state

Do not commit:

- `.env` or any file containing API keys, private keys, or webhook URLs
- `.runtime/` (alert state and halt file)
- host-specific deployment files (`docker/sites/*.caddy`, `docker/compose.local.yaml`)
- database dumps

The data collectors use unauthenticated Polymarket, AWC, IEM, Open-Meteo, FMI,
JMA and NEA endpoints. The secrets are:

- `POSTGRES_PASSWORD` and the database URLs that contain it
- `ADMIN_PASSWORD`, `ADMIN_SECRET` and `ADMIN_API_TOKEN`
- `ALERT_WEBHOOK_URL`, `TRADE_WEBHOOK_URL` and `TELEGRAM_BOT_TOKEN`
- `POLYMARKET_PRIVATE_KEY`, for live mode only
