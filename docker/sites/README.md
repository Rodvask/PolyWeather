# Host-specific Caddy sites

`docker/Caddyfile` serves only PolyWeather. When the same host runs other
services behind this Caddy instance, put one site block per file here, for
example `docker/sites/example.caddy`:

```caddyfile
example.com {
	reverse_proxy other-app:3000
}
```

`*.caddy` files in this directory are ignored by git and mounted read-only at
`/etc/caddy/sites`. Upstreams must be reachable from the `web` container; attach
it to their Docker network with an untracked `docker/compose.local.yaml`
overlay, which `make docker-*` picks up automatically:

```yaml
services:
  web:
    networks:
      edge: {}
networks:
  edge:
    external: true
    name: my-edge-network
```

Reload after editing: `docker compose -f docker/compose.yaml restart web`.
