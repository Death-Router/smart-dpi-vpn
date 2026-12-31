import json
import urllib.error

import pytest

from app import github


class FakeResponse:
    def __init__(self, payload, etag='"v1"'):
        self._data = json.dumps(payload).encode("utf-8")
        self.headers = {"ETag": etag}

    def read(self, _n=-1):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def http_error(code, headers):
    return urllib.error.HTTPError(
        "https://api.github.com/x", code, "msg", headers, None
    )


def call(url="https://api.github.com/x"):
    return github.request_json(
        url, user_agent="test-agent", timeout=1, error_cls=RuntimeError
    )


def test_etag_cache_and_304(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_CACHE_DIR", str(tmp_path))
    calls = []

    def first(request, timeout=0):
        calls.append({k.lower(): v for k, v in request.header_items()})
        return FakeResponse({"tag_name": "v1.0.0"})

    monkeypatch.setattr(github.urllib.request, "urlopen", first)
    assert call() == {"tag_name": "v1.0.0"}
    assert calls[0]["user-agent"] == "test-agent"

    def second(request, timeout=0):
        calls.append({k.lower(): v for k, v in request.header_items()})
        raise http_error(304, {"ETag": '"v1"'})

    monkeypatch.setattr(github.urllib.request, "urlopen", second)
    assert call() == {"tag_name": "v1.0.0"}, "304 отдаёт данные из кэша"
    assert calls[1]["if-none-match"] == '"v1"'


def test_rate_limit_message_has_reset_time(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_CACHE_DIR", str(tmp_path))

    def limited(request, timeout=0):
        raise http_error(
            403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "4102444800"}
        )

    monkeypatch.setattr(github.urllib.request, "urlopen", limited)
    with pytest.raises(RuntimeError, match="лимит запросов GitHub"):
        call()
    with pytest.raises(RuntimeError, match="сброс в"):
        call()


def test_rate_limit_falls_back_to_cached_data(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(
        github.urllib.request,
        "urlopen",
        lambda request, timeout=0: FakeResponse({"tag_name": "v1.0.0"}),
    )
    assert call() == {"tag_name": "v1.0.0"}

    def limited(request, timeout=0):
        raise http_error(403, {"x-ratelimit-remaining": "0"})

    monkeypatch.setattr(github.urllib.request, "urlopen", limited)
    assert call() == {"tag_name": "v1.0.0"}, "при лимите показываем прошлый ответ"


def test_token_is_sent_when_configured(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")
    seen = {}

    def capture(request, timeout=0):
        seen.update({k.lower(): v for k, v in request.header_items()})
        return FakeResponse({"ok": True})

    monkeypatch.setattr(github.urllib.request, "urlopen", capture)
    assert call() == {"ok": True}
    assert seen["authorization"] == "Bearer ghp_test"


def test_cache_read_write_and_rate_limit_edge_cases(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_CACHE_DIR", str(tmp_path / "cache"))
    path = github._cache_path("https://api.github.com/cache-edge")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{bad", encoding="utf-8")
    assert github._read_cache(path) is None
    path.write_text('{"foo": 1}', encoding="utf-8")
    assert github._read_cache(path) is None
    path.write_text('{"etag": 5, "data": {"a": 1}}', encoding="utf-8")
    assert github._read_cache(path) == ("", {"a": 1})

    with monkeypatch.context() as m:
        m.setattr(github.os, "replace",
                  lambda *_a: (_ for _ in ()).throw(OSError("no fd")))
        github._write_cache(path, '"x"', {"b": 2})  # ошибка проглатывается

    assert github._rate_limit_message(None) is None
    assert github._rate_limit_message({"x-ratelimit-remaining": "5"}) is None
    msg = github._rate_limit_message({
        "x-ratelimit-remaining": "0", "x-ratelimit-reset": "bad",
    })
    assert msg and "лимит запросов GitHub" in msg and "исчерпан" in msg

    def fail_404(request, timeout=0):
        raise http_error(500, {})

    monkeypatch.setattr(github.urllib.request, "urlopen", fail_404)
    with pytest.raises(RuntimeError, match="GitHub недоступен"):
        call("https://api.github.com/e1")

    def fail_net(request, timeout=0):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(github.urllib.request, "urlopen", fail_net)
    with pytest.raises(RuntimeError, match="GitHub недоступен"):
        call("https://api.github.com/e2")

    monkeypatch.setattr(
        github.urllib.request, "urlopen",
        lambda request, timeout=0: FakeResponse({"big": True}),
    )
    with pytest.raises(RuntimeError, match="слишком большой"):
        github.request_json("https://api.github.com/e3", user_agent="a",
                            timeout=1, error_cls=RuntimeError, max_bytes=2)

    class BadJson(FakeResponse):
        def __init__(self):
            self._data = b"\xff\xfe"
            self.headers = {}

    monkeypatch.setattr(
        github.urllib.request, "urlopen",
        lambda request, timeout=0: BadJson(),
    )
    with pytest.raises(RuntimeError, match="некорректный ответ"):
        call("https://api.github.com/e4")

    # 304 без кэша -> обычная ошибка
    def err304(request, timeout=0):
        raise http_error(304, {})

    monkeypatch.setattr(github.urllib.request, "urlopen", err304)
    with pytest.raises(RuntimeError, match="GitHub недоступен"):
        call("https://api.github.com/e5")


def test_token_from_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_CACHE_DIR", str(tmp_path))
    token_file = tmp_path / "github_token"
    token_file.write_text("ghp_file\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_TOKEN_FILE", str(token_file))
    seen = {}

    def capture(request, timeout=0):
        seen.update({k.lower(): v for k, v in request.header_items()})
        return FakeResponse({"ok": True})

    monkeypatch.setattr(github.urllib.request, "urlopen", capture)
    assert call() == {"ok": True}
    assert seen["authorization"] == "Bearer ghp_file"