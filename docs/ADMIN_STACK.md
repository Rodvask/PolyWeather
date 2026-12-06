# ADR: admin stack

Status: accepted · 2026-11-12

## Context

PolyWeather already runs Python 3.13 for research, simulation and
paper execution. The admin console is a **read-only, authenticated operations UI**:
health, model registry, paper ledger, data freshness and autonomy readiness. It
serves a handful of operators, not public traffic. There are no writes, no SEO
requirements and no need for server-side rendering of public pages.

The decision therefore optimizes for: proximity to the Python domain, one production
runtime, a stable typed API, and a frontend ecosystem with mature tables/charts.
Raw request throughput is a secondary concern.

## Options considered

| Option | Strengths | Costs | Fit |
|---|---|---|---|
| **FastAPI + React/Vite SPA** | Reuses Python store, Pydantic, psycopg; one process serves API + static build; React ecosystem for tables/charts; no Node runtime in production | Two build toolchains (Python + npm); SPA needs a client-side auth gate | **Best** |
| FastAPI + Astro + React islands | Static shell, file routing, zero-JS by default; can reuse React components | Every page is interactive, so the islands advantage mostly disappears; extra framework layer; auth still lives in FastAPI | Good, but unnecessary |
| Next.js + FastAPI | Strong app framework, RSC, largest React ecosystem | Second server/runtime (Node) or static export with weaker route protection; more deployment surface | Overkill |
| SvelteKit + FastAPI | Excellent DX, small bundles, fast UI | Smaller ecosystem/hiring pool for data grids and admin patterns | Viable if team prefers Svelte |
| Go (Chi/Huma) + React | Small binary, low memory, simple concurrency | Duplicate SQL/domain/auth; second language; no Pydantic/OpenAPI continuity | Not justified at this scale |
| Rust (Axum) + React | Best p99 and memory footprint | Highest implementation and compile cost; duplicate domain; performance is not the bottleneck | Reserve for hot ingestion paths |
| TypeScript API (Fastify/Hono/Nest) + React | One language across frontend/backend | Duplicates the Python domain and the database contract; cannot replace the Python execution layer | Not viable |
| FastAPI + Jinja/HTMX | Fewest moving parts, server-rendered, simple auth | Richer interactions (filters, live refresh, client tables) become custom JS | Good fallback, not the target UX |

Framework benchmarks do not change the decision: at this dashboard's QPS, query
latency and correctness dominate. The July 2026 PostgreSQL benchmark shows FastAPI
can be competitive when deployed with multiple workers, uvloop and per-worker pools,
but also that Python per-request CPU cost is real; neither fact matters for a
read-only internal UI with tens of requests per minute.
([benchmark](https://npgsqlrest.github.io/blog/benchmarks-2026-07/fastapi.html))

Astro is excellent for content-first sites and selective hydration
([Astro islands](https://docs.astro.build/en/concepts/islands)), but an authenticated
dashboard is app-shaped: nearly every screen is interactive and SEO is irrelevant.
The same trade-off is summarized in current framework comparisons: Next.js/React for
applications, Astro for content, SvelteKit for lean interactive apps
([comparison](https://codecudos.com/blog/nextjs-vs-astro-vs-sveltekit-2026)).

## Decision

- **Backend:** Python 3.13/3.14 + FastAPI 0.162.5 + Pydantic v2 + psycopg 3.3.9,
  served by uvicorn 0.54. The API is read-only, versioned under `/api/v1`, authenticated with a
  signed HttpOnly session cookie (or bearer token for automation).
- **Frontend:** React 19.3 + TypeScript 7 + Vite 8, using React Router 7 and
  TanStack Query 5. Dependencies are pinned to the latest releases. Static assets are served by FastAPI from `web/admin/dist`.
- **Charts:** small server-shaped SVG payloads rendered by React components. No
  charting runtime until a real need appears; `uPlot` is the fallback for dense time
  series.
- **Styling:** a token-based CSS design system maintained in-repo. No utility
  framework; the UI is bespoke and small.
- **Production:** one container/process. The Docker build has a Node stage that emits
  static assets; the runtime image has no Node.
- **Security:** set `ADMIN_DATABASE_URL` to a read-only Postgres role (falls back to
  `DATABASE_URL`), short statement timeout,
  session cookie with `HttpOnly`/`SameSite=Lax`, origin checks on auth mutations,
  rate-limited login, and no write routes in the admin process.

## Deployment

- Local: `make web` builds `web/admin/dist`; `make admin` serves it on
  `127.0.0.1:8080`. The process refuses to start without `ADMIN_PASSWORD` unless
  `ADMIN_ALLOW_ANONYMOUS=1` is explicitly set on a loopback bind. With a password,
  `ADMIN_SECRET` (32+ characters, signs session cookies) is required; it is never
  derived from the password. Rotate `ADMIN_SECRET` to invalidate every session.
- Docker: the Node build stage emits the static assets into the runtime image; the
  app service runs `scripts/admin_server.py` under supervisord. The port is published
  only on host loopback (`127.0.0.1:8080`). Without a password the process logs why it
  exited and the data/paper jobs continue unaffected.
- Remote HTTPS: the compose stack adds `web` (Caddy) on ports 80/443, with
  `docker/Caddyfile` terminating TLS and reverse-proxying to `app:8080`. It obtains
  and renews a Let's Encrypt certificate for
  `5-189-164-189.sslip.io`; set `ADMIN_COOKIE_SECURE=1` (already set by compose) so
  the session cookie is `Secure`. The admin host port stays loopback-only; do not
  publish `8080` directly. Uvicorn trusts forwarded headers only from Caddy's
  pinned `172.20.0.4` (`FORWARDED_ALLOW_IPS`), and Caddy overwrites
  `X-Forwarded-For` with the real remote host, so login rate limits are per client
  rather than per proxy. UFW must allow 80/tcp and 443/tcp (and 443/udp for HTTP/3).
  If the public IP changes, update the hostname in `docker/Caddyfile` and restart
  `web`. For a no-public-port alternative, use an SSH tunnel:
  `ssh -L 8080:127.0.0.1:8080 user@vps`, then open `http://127.0.0.1:8080`.
- systemd: `polyweather-admin.service` is part of `polyweather.target`. It is
  optional in effect: a missing password produces a clean exit, not a restart loop.
- `ADMIN_ALLOW_ANONYMOUS` and `ADMIN_PASSWORD` are mutually exclusive; the server
  refuses to start if both are set.
- Authentication: signed HttpOnly `SameSite=Lax` cookie, 12-hour default lifetime,
  per-IP login rate limiting with `Retry-After`, origin checks on login/logout, and
  no write handlers. HSTS is emitted when `ADMIN_COOKIE_SECURE=1`.
- Readiness: `/healthz` checks the process, `/readyz` checks Postgres, and all API
  responses are `Cache-Control: no-store`. SPA HTML is `no-store`; hashed assets are
  immutable.
  Automation can use `ADMIN_API_TOKEN` as a bearer token.

## Consequences

- The API contract is explicit and testable; the frontend consumes JSON only.
- The admin process cannot mutate pipeline state, by construction.
- A frontend build is required before deployment, but not at runtime.
- If the UI later needs server-rendered marketing/docs, add Astro beside the app;
  do not rewrite the dashboard.
- If a query becomes too slow, optimize SQL/materialized views before considering a
  second backend language.

## Rejected alternatives

- **Go/Rust API:** no throughput requirement, and would duplicate the Python
  data-access layer and operator auth. Rust remains an option for isolated hot paths
  if profiling proves a need.
- **Next.js:** its server runtime and RSC model do not buy anything when FastAPI owns
  the data and the UI is behind auth. Static export weakens route-level protection.
- **Astro as the primary UI:** the dashboard is mostly interactive, so selective
  hydration does not pay for the extra framework layer.
- **Full TypeScript stack:** incompatible with the existing Python domain.
