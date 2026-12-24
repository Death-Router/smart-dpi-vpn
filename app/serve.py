"""Запуск uvicorn с опциональным TLS (WEB_TLS_CERT + WEB_TLS_KEY).

Без сертификатов панель работает как раньше по HTTP (только LAN).
С заданной парой файлов uvicorn терминирует TLS сам; healthcheck тоже
переключается на https (см. app/healthcheck.py).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping


def uvicorn_options(env: Mapping[str, str] | None = None) -> dict:
    values = os.environ if env is None else env
    host = (values.get("WEB_HOST") or "0.0.0.0").strip() or "0.0.0.0"
    port_raw = (values.get("WEB_CONTAINER_PORT") or "8080").strip() or "8080"
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise ValueError(f"WEB_CONTAINER_PORT не число: {port_raw!r}") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"WEB_CONTAINER_PORT вне диапазона 1..65535: {port}")

    cert = (values.get("WEB_TLS_CERT") or "").strip()
    key = (values.get("WEB_TLS_KEY") or "").strip()
    if bool(cert) != bool(key):
        raise ValueError("WEB_TLS_CERT и WEB_TLS_KEY должны быть заданы вместе")

    options: dict = {"host": host, "port": port}
    if cert and key:
        options["ssl_certfile"] = cert
        options["ssl_keyfile"] = key
    return options


def main() -> int:
    try:
        options = uvicorn_options()
    except ValueError as exc:
        print(f"zapret2-web: {exc}", file=sys.stderr)
        return 2
    import uvicorn

    uvicorn.run("app.main:app", **options)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
