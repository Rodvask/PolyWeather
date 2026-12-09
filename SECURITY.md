# Security

PolyWeather trades on paper by default. Live mode reads `POLYMARKET_PRIVATE_KEY`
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

The data collectors use unauthenticated Polymarket, AWC and IEM endpoints. The
secrets are `ALERT_WEBHOOK_URL` and, for live mode only, `POLYMARKET_PRIVATE_KEY`.
