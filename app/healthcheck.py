"""Docker HEALTHCHECK: GET /api/health по HTTP или HTTPS (если включён TLS)."""

from __future__ import annotations

import os
import ssl
import sys
import urllib.request
from collections.abc import Mapping


def health_url(env: Mapping[str, str] | None = None) -> str:
    values = os.environ if env is None else env
    port = (values.get("WEB_CONTAINER_PORT") or "8080").strip() or "8080"
    scheme = "https" if (values.get("WEB_TLS_CERT") or "").strip() else "http"
    return f"{scheme}://127.0.0.1:{port}/api/health"


def main() -> int:
    url = health_url()
    try:
        kwargs: dict = {"timeout": 3}
        if url.startswith("https://"):
            # Сертификат панели может быть самоподписанным.
            kwargs["context"] = ssl._create_unverified_context()
        with urllib.request.urlopen(url, **kwargs) as response:  # noqa: S310 - локальный URL
            return 0 if getattr(response, "status", 200) == 200 else 1
    except Exception as exc:  # noqa: BLE001
        print(f"healthcheck: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
