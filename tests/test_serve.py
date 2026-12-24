"""Тесты запуска панели: HTTP/HTTPS-опции и healthcheck."""

import pytest

from app.healthcheck import health_url
from app.serve import uvicorn_options


def test_uvicorn_options_default_http():
    opts = uvicorn_options({})
    assert opts == {"host": "0.0.0.0", "port": 8080}
    assert health_url({}) == "http://127.0.0.1:8080/api/health"


def test_uvicorn_options_tls():
    env = {
        "WEB_TLS_CERT": "/certs/server.crt",
        "WEB_TLS_KEY": "/certs/server.key",
        "WEB_HOST": "127.0.0.1",
        "WEB_CONTAINER_PORT": "9443",
    }
    opts = uvicorn_options(env)
    assert opts == {
        "host": "127.0.0.1",
        "port": 9443,
        "ssl_certfile": "/certs/server.crt",
        "ssl_keyfile": "/certs/server.key",
    }
    assert health_url(env) == "https://127.0.0.1:9443/api/health"


@pytest.mark.parametrize(
    "env,match",
    [
        ({"WEB_TLS_CERT": "/certs/server.crt"}, "вместе"),
        ({"WEB_TLS_KEY": "/certs/server.key"}, "вместе"),
        ({"WEB_CONTAINER_PORT": "abc"}, "не число"),
        ({"WEB_CONTAINER_PORT": "70000"}, "вне диапазона"),
    ],
)
def test_uvicorn_options_rejects_invalid_tls_or_port(env, match):
    with pytest.raises(ValueError, match=match):
        uvicorn_options(env)
