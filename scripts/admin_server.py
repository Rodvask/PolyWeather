"""Run the read-only PolyWeather admin server with uvicorn."""

from __future__ import annotations

import logging
import os

import uvicorn

from polyweather.admin.app import create_app
from polyweather.admin.config import AdminConfig, AdminConfigError


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        config = AdminConfig.from_env()
        config.validate()
    except (AdminConfigError, ValueError) as exc:
        logging.error("admin console disabled: %s", exc)
        return
    uvicorn.run(
        create_app(config),
        host=config.host,
        port=config.port,
        log_level="info",
        access_log=False,
        server_header=False,
        proxy_headers=True,
        forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )


if __name__ == "__main__":
    main()
