# Security

PolyWeather is a research and paper-trading project by default. It must never
have live Polymarket credentials committed to the repository.

## Reporting a vulnerability

Please use GitHub's private **Report a vulnerability** / Security Advisory flow
for the repository. Do not open a public issue with exploit details or secrets.

Include the affected script or module, the impact, and the smallest safe
reproduction you can provide.

## Secrets and local state

Do not commit:

- `.env` or any file containing API keys, private keys, or webhook URLs
- `.runtime/` (alert state)
- `artifacts/` (local model/report outputs)
- database dumps or exported prediction data

The public collectors use unauthenticated Polymarket, NWS, Open-Meteo, and IEM
endpoints. The only optional secret is `ALERT_WEBHOOK_URL` for health alerts.
