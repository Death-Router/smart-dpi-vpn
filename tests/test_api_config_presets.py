"""Покрытие роутеров config.py и presets.py (ветки успеха/ошибок)."""
from __future__ import annotations

import base64
import json
import threading

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config_store import ConfigError, ConfigNotFound, ConfigStore
from app.control import ControlError
from app.presets import PresetError, PresetNotFound
from app.routers import presets as presets_router
from app.strategies import StrategyError
from app.validator import DryRunError


def auth_header() -> dict:
    token = base64.b64encode(b"admin:test-password-123").decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture()
def client():
    with TestClient(main.app) as test_client:
        yield test_client


CFG_TEXT = (
    'FWTYPE=nftables\n'
    'NFQWS2_PORTS_TCP=80,443\n'
    'NFQWS2_PORTS_UDP=443\n'
    'NFQWS2_OPT="--filter-tcp=443 --hostlist=/opt/zapret2/ipset/hosts.txt"\n'
)


class FakeStore:
    """Минимальная заглушка ConfigStore для веток ошибок."""

    def __init__(self, read_exc=None, write_exc=None, content=""):
        self._lock = threading.RLock()
        self.path = "fake/config"
        self.display_path = "/opt/zapret2/config"
        self.read_exc = read_exc
        self.write_exc = write_exc
        self.content = content

    def read(self) -> dict:
        if self.read_exc is not None:
            raise self.read_exc
        return {"path": self.display_path, "content": self.content, "size": len(self.content), "mtime": "t"}

    def write(self, content: str) -> dict:
        if self.write_exc is not None:
            raise self.write_exc
        self.content = content
        return {"path": self.display_path, "content": content, "size": len(content), "mtime": "t"}


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    path = tmp_path / "config"
    path.write_text(CFG_TEXT, encoding="utf-8")
    store = ConfigStore(str(path))
    monkeypatch.setattr(main, "config_store", store)
    return path


# --- config ----------------------------------------------------------------

def test_config_read_schema_and_write(client, cfg, monkeypatch):
    h = auth_header()
    r = client.get("/api/config", headers=h)
    assert r.status_code == 200 and "FWTYPE" in r.json()["content"]
    schema = client.get("/api/config/schema", headers=h)
    assert schema.status_code == 200
    names = {p["name"] for p in schema.json()["params"]}
    assert {"FWTYPE", "NFQWS2_OPT"} <= names
    fw = next(p for p in schema.json()["params"] if p["name"] == "FWTYPE")
    assert fw["type"] == "enum" and "nftables" in fw["options"]

    upd = client.put("/api/config", json={"content": CFG_TEXT + "DISABLE_IPV6=1\n"}, headers=h)
    assert upd.status_code == 200 and "DISABLE_IPV6=1" in cfg.read_text(encoding="utf-8")

    # ошибки чтения/записи
    monkeypatch.setattr(main, "config_store", FakeStore(read_exc=ConfigNotFound("нет конфига")))
    assert client.get("/api/config", headers=h).status_code == 404
    assert client.get("/api/config/schema", headers=h).status_code == 404
    monkeypatch.setattr(main, "config_store", FakeStore(read_exc=ConfigError("битый")))
    assert client.get("/api/config", headers=h).status_code == 500
    assert client.get("/api/config/schema", headers=h).status_code == 500
    monkeypatch.setattr(main, "config_store", FakeStore(write_exc=ConfigNotFound("нет")))
    assert client.put("/api/config", json={"content": "X=1\n"}, headers=h).status_code == 404
    monkeypatch.setattr(main, "config_store", FakeStore(write_exc=ConfigError("битый")))
    assert client.put("/api/config", json={"content": "X=1\n"}, headers=h).status_code == 400

    # во время обновления запись конфига запрещена
    monkeypatch.setattr(main, "config_store", ConfigStore(str(cfg)))
    monkeypatch.setattr(main.updater, "status", lambda: {"running": True})
    assert client.put("/api/config", json={"content": "X=1\n"}, headers=h).status_code == 409


def test_config_values(client, cfg, monkeypatch):
    h = auth_header()
    r = client.put("/api/config/values",
                   json={"updates": {"FWTYPE": {"value": "iptables", "enabled": True}}}, headers=h)
    assert r.status_code == 200 and r.json()["changed"] is True and r.json()["applied"] == ["FWTYPE"]
    assert "FWTYPE=iptables" in cfg.read_text(encoding="utf-8")

    # без изменений
    r = client.put("/api/config/values",
                   json={"updates": {"FWTYPE": {"value": "iptables", "enabled": True}}}, headers=h)
    assert r.status_code == 200 and r.json()["changed"] is False

    # смена стратегии сбрасывает активный пресет
    from app import presets
    presets.set_active("local/my-preset")
    r = client.put("/api/config/values",
                   json={"updates": {"NFQWS2_OPT": {"value": "--filter-tcp=80", "enabled": True}}}, headers=h)
    assert r.status_code == 200 and r.json()["changed"] is True
    assert presets.get_active() is None

    # ошибки валидации
    assert client.put("/api/config/values", json={"updates": {"NOPE": {"value": "1"}}}, headers=h).status_code == 400
    assert client.put("/api/config/values", json={"updates": {"FWTYPE": {"value": None}}}, headers=h).status_code == 400
    assert client.put("/api/config/values",
                      json={"updates": {"FWTYPE": {"value": "bad-enum"}}}, headers=h).status_code == 400
    assert client.put("/api/config/values",
                      json={"updates": {"NFQWS2_OPT": {"value": "--filter-tcp=80", "enabled": False}}},
                      headers=h).status_code == 400
    too_many = {f"K{i}": {"value": "1"} for i in range(201)}
    assert client.put("/api/config/values", json={"updates": too_many}, headers=h).status_code == 400

    fake = FakeStore(content=CFG_TEXT)
    monkeypatch.setattr(main, "config_store", fake)
    fake.write = lambda content: (_ for _ in ()).throw(ConfigNotFound("нет"))
    assert client.put("/api/config/values",
                      json={"updates": {"FWTYPE": {"value": "iptables"}}}, headers=h).status_code == 404
    fake.write = lambda content: (_ for _ in ()).throw(ConfigError("bad"))
    assert client.put("/api/config/values",
                      json={"updates": {"FWTYPE": {"value": "iptables"}}}, headers=h).status_code == 400


def test_strategies_read_validate_and_errors(client, cfg, monkeypatch):
    h = auth_header()
    r = client.get("/api/strategies", headers=h)
    assert r.status_code == 200
    first = r.json()["strategies"][0]
    assert first["name"] and "--filter-tcp=443" in " ".join(first["lines"])
    assert r.json()["ports"] == {"tcp": "80,443", "udp": "443"}

    # нет NFQWS2_OPT -> 404
    path = main.config_store.path
    original = path.read_text(encoding="utf-8")
    path.write_text("FWTYPE=nftables\n", encoding="utf-8")
    assert client.get("/api/strategies", headers=h).status_code == 404
    path.write_text(original, encoding="utf-8")

    # валидация
    assert client.post("/api/strategies/validate", json={"strategies": []}, headers=h).status_code == 400
    seen = {}
    monkeypatch.setattr(main.dry_run, "validate",
                        lambda g, opts: seen.update(g=list(g), opts=list(opts)) or {"ok": True, "skipped": False})
    r = client.post("/api/strategies/validate",
                    json={"strategies": [{"name": "s1", "lines": ["--filter-tcp=80"]}]}, headers=h)
    assert r.status_code == 200 and r.json()["ok"] is True
    assert seen["opts"] and "--filter-tcp=80" in seen["opts"]

    monkeypatch.setattr(main.dry_run, "validate",
                        lambda g, opts: (_ for _ in ()).throw(DryRunError("dry fail")))
    assert client.post("/api/strategies/validate",
                       json={"strategies": [{"name": "s1", "lines": ["--filter-tcp=80"]}]},
                       headers=h).status_code == 400
    # StrategyError при сборке (пустое имя/битые строки)
    assert client.post("/api/strategies/validate",
                       json={"strategies": [{"name": "s 1", "lines": ["--filter-tcp=80"]}]},
                       headers=h).status_code == 400


def test_strategies_put_and_restart(client, cfg, monkeypatch):
    h = auth_header()
    calls = []
    monkeypatch.setattr(main.dry_run, "validate", lambda g, opts: {"ok": True, "skipped": False})
    monkeypatch.setattr(main.control, "action",
                        lambda action: calls.append(action) or {"ok": True, "state": "active"})
    # пустой список стратегий
    assert client.put("/api/strategies", json={"strategies": []}, headers=h).status_code == 400

    # без изменений: возвращаем строки как есть (без --name=), тогда
    # сериализация совпадает с исходным NFQWS2_OPT
    cur = client.get("/api/strategies", headers=h).json()
    unchanged = {
        "strategies": [{"name": "", "lines": s["lines"]} for s in cur["strategies"]],
        "global_lines": cur["global_lines"],
        "ports": cur["ports"],
        "merge_ports": True,
        "restart": False,
        "validate": False,
    }
    r = client.put("/api/strategies", json=unchanged, headers=h)
    assert r.status_code == 200 and r.json()["changed"] is False

    body = {
        "strategies": [{"name": "443", "lines": ["--filter-tcp=8443 --hostlist=/opt/zapret2/ipset/hosts.txt"]}],
        "ports": {"tcp": "8443", "udp": "443"},
        "merge_ports": False,
        "restart": True,
        "validate": True,
    }
    r = client.put("/api/strategies", json=body, headers=h)
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True and data["changed"] is True
    assert data["status"] == {"ok": True, "state": "active"} and calls == ["restart"]
    assert "NFQWS2_PORTS_TCP=8443" in cfg.read_text(encoding="utf-8")

    # merge_ports=True (объединение с текущими)
    body2 = {
        "strategies": [{"name": "443", "lines": ["--filter-tcp=443 --hostlist=/opt/zapret2/ipset/hosts.txt"]}],
        "ports": {"tcp": "80,443", "udp": ""},
        "merge_ports": True,
        "restart": False,
        "validate": False,
        "global_lines": ["--qnum=9999"],
    }
    r = client.put("/api/strategies", json=body2, headers=h)
    assert r.status_code == 200
    assert r.json()["changed"] is True and "status" not in r.json()

    # restart завершился ошибкой -> не 500, а restart_error
    monkeypatch.setattr(main.control, "action",
                        lambda action: (_ for _ in ()).throw(ControlError("restart boom")))
    body["strategies"][0]["lines"] = ["--filter-tcp=9443"]
    body["validate"] = False
    r = client.put("/api/strategies", json=body, headers=h)
    assert r.status_code == 200 and r.json()["restart_error"] == "restart boom"

    # конфиг изменился между проверкой и записью -> 409
    def race_validate(g, opts):
        p = main.config_store.path
        p.write_text(p.read_text(encoding="utf-8") + "# changed\n", encoding="utf-8")
        return {"ok": True, "skipped": False}

    monkeypatch.setattr(main.dry_run, "validate", race_validate)
    body["strategies"][0]["lines"] = ["--filter-tcp=10443"]
    body["validate"] = True
    body["restart"] = False
    r = client.put("/api/strategies", json=body, headers=h)
    assert r.status_code == 409

    # ошибка dry-run в PUT
    monkeypatch.setattr(main.dry_run, "validate",
                        lambda g, opts: (_ for _ in ()).throw(DryRunError("bad opts")))
    assert client.put("/api/strategies", json=body, headers=h).status_code == 400

    # ошибка записи конфига
    monkeypatch.setattr(main.dry_run, "validate", lambda g, opts: {"ok": True})
    monkeypatch.setattr(main.config_store, "write",
                        lambda content: (_ for _ in ()).throw(ConfigError("write fail")))
    assert client.put("/api/strategies", json={**body, "validate": False}, headers=h).status_code == 400


# --- presets ---------------------------------------------------------------

PREVIEW = {
    "name": "p1",
    "global_lines": [],
    "strategies": [{"name": "s", "lines": ["--filter-tcp=443"], "summary": {}}],
    "ports": {"tcp": "443", "udp": ""},
    "filename": "p1.txt",
    "report": {"hostlists": 0},
}


def test_presets_crud_routes(client, monkeypatch):
    h = auth_header()
    monkeypatch.setattr(presets_router, "list_presets", lambda s=None: [{"name": "p1"}])
    monkeypatch.setattr(presets_router, "list_sets", lambda: [{"id": "local"}])
    monkeypatch.setattr(presets_router, "get_active_preset", lambda: None)
    monkeypatch.setattr(presets_router, "list_remote_sources", lambda: [{"id": "zui"}])
    r = client.get("/api/presets", headers=h)
    assert r.status_code == 200 and r.json()["presets"][0]["name"] == "p1"
    assert client.get("/api/presets/sources", headers=h).json()["sources"][0]["id"] == "zui"

    monkeypatch.setattr(presets_router, "read_preset", lambda name, set_id: {"name": name, "content": "--filter-tcp=443\n"})
    assert client.get("/api/presets/p1", headers=h).status_code == 200
    monkeypatch.setattr(presets_router, "read_preset",
                        lambda name, set_id: (_ for _ in ()).throw(PresetNotFound("нет")))
    assert client.get("/api/presets/p1", headers=h).status_code == 404
    monkeypatch.setattr(presets_router, "read_preset",
                        lambda name, set_id: (_ for _ in ()).throw(PresetError("битый")))
    assert client.get("/api/presets/p1", headers=h).status_code == 400

    monkeypatch.setattr(presets_router, "save_preset", lambda name, content, set_id: {"ok": True, "name": name})
    assert client.put("/api/presets/p1", json={"content": "x"}, headers=h).status_code == 200
    monkeypatch.setattr(presets_router, "save_preset",
                        lambda name, content, set_id: (_ for _ in ()).throw(PresetNotFound("нет")))
    assert client.put("/api/presets/p1", json={"content": "x"}, headers=h).status_code == 404
    monkeypatch.setattr(presets_router, "save_preset",
                        lambda name, content, set_id: (_ for _ in ()).throw(PresetError("bad")))
    assert client.put("/api/presets/p1", json={"content": "x"}, headers=h).status_code == 400

    monkeypatch.setattr(presets_router, "delete_preset", lambda name, set_id: None)
    assert client.delete("/api/presets/p1", headers=h).json()["ok"] is True
    monkeypatch.setattr(presets_router, "delete_preset",
                        lambda name, set_id: (_ for _ in ()).throw(PresetNotFound("нет")))
    assert client.delete("/api/presets/p1", headers=h).status_code == 404
    monkeypatch.setattr(presets_router, "delete_preset",
                        lambda name, set_id: (_ for _ in ()).throw(PresetError("bad")))
    assert client.delete("/api/presets/p1", headers=h).status_code == 400

    monkeypatch.setattr(presets_router, "copy_preset", lambda a, b, s: {"copied": b})
    assert client.post("/api/presets/copy", json={"name": "a", "new_name": "b"}, headers=h).status_code == 200
    monkeypatch.setattr(presets_router, "copy_preset",
                        lambda a, b, s: (_ for _ in ()).throw(PresetNotFound("нет")))
    assert client.post("/api/presets/copy", json={"name": "a", "new_name": "b"}, headers=h).status_code == 404
    monkeypatch.setattr(presets_router, "copy_preset",
                        lambda a, b, s: (_ for _ in ()).throw(PresetError("bad")))
    assert client.post("/api/presets/copy", json={"name": "a", "new_name": "b"}, headers=h).status_code == 400


def test_presets_convert_upload(client, monkeypatch):
    h = auth_header()
    monkeypatch.setattr(presets_router, "convert_preset",
                        lambda data, name: {"global_lines": [], "strategies": [], "ports": {}})
    r = client.post("/api/presets/convert",
                    files={"file": ("p.txt", b"--filter-tcp=443\n", "text/plain")}, headers=h)
    assert r.status_code == 200 and r.json()["strategies"] == []

    async def bad_upload(file, limit):
        raise OSError("disk error")
    monkeypatch.setattr(presets_router, "read_upload", bad_upload)
    assert client.post("/api/presets/convert",
                       files={"file": ("p.txt", b"x", "text/plain")}, headers=h).status_code == 400
    assert client.post("/api/presets/import",
                       files={"file": ("p.zip", b"x", "application/zip")}, headers=h).status_code == 400


def test_presets_check_sync_and_stream(client, monkeypatch):
    h = auth_header()

    def fake_check(source, progress=None):
        if progress:
            progress({"stage": "download", "message": "качаю", "fraction": 0.5, "current": 1, "total": 2})
        return {"source": source, "presets": 1}

    monkeypatch.setattr(presets_router, "check_remote_presets", fake_check)
    r = client.post("/api/presets/check", json={"source": "zui"}, headers=h)
    assert r.status_code == 200 and r.json()["presets"] == 1

    stream = client.post("/api/presets/check/stream", json={"source": "zui"}, headers=h)
    assert stream.status_code == 200
    lines = [json.loads(x) for x in stream.text.strip().splitlines()]
    assert lines[0]["type"] == "progress" and lines[0]["stage"] == "download"
    assert lines[-1]["type"] == "result" and lines[-1]["data"]["presets"] == 1

    def bad_check(source, progress=None):
        raise PresetError("нет источника")
    monkeypatch.setattr(presets_router, "check_remote_presets", bad_check)
    assert client.post("/api/presets/check", json={"source": "bad"}, headers=h).status_code == 400
    stream = client.post("/api/presets/check/stream", json={"source": "bad"}, headers=h)
    lines = [json.loads(x) for x in stream.text.strip().splitlines()]
    assert lines[-1] == {"type": "error", "message": "нет источника"}

    monkeypatch.setattr(presets_router, "sync_remote_presets",
                        lambda source, overwrite, validator=None, progress=None: {"source": source, "new": 2})
    r = client.post("/api/presets/sync", json={"source": "zui"}, headers=h)
    assert r.status_code == 200 and r.json()["new"] == 2
    monkeypatch.setattr(presets_router, "sync_remote_presets",
                        lambda *a, **k: (_ for _ in ()).throw(PresetError("sync fail")))
    assert client.post("/api/presets/sync", json={"source": "zui"}, headers=h).status_code == 400

    monkeypatch.setattr(presets_router, "sync_remote_presets",
                        lambda source, overwrite, validator=None, progress=None: {"new": 1})
    r = client.post("/api/presets/sync/stream", json={"source": "zui"}, headers=h)
    last = json.loads(r.text.strip().splitlines()[-1])
    assert last["type"] == "result" and last["data"]["new"] == 1
    monkeypatch.setattr(presets_router, "sync_remote_presets",
                        lambda *a, **k: (_ for _ in ()).throw(PresetError("sync err")))
    r = client.post("/api/presets/sync/stream", json={"source": "zui"}, headers=h)
    last = json.loads(r.text.strip().splitlines()[-1])
    assert last == {"type": "error", "message": "sync err"}


def test_presets_preview_apply_and_import(client, monkeypatch):
    h = auth_header()
    monkeypatch.setattr(presets_router, "read_preset",
                        lambda name, set_id: {"name": name, "content": "--filter-tcp=443\n", "missing": []})
    monkeypatch.setattr(presets_router, "convert_preset",
                        lambda data, name: {"name": name, "global_lines": [], "ports": {"tcp": "443", "udp": ""},
                                            "strategies": [{"name": "s", "lines": ["--filter-tcp=443"]}]})
    monkeypatch.setattr(main.dry_run, "validate", lambda g, opts: {"ok": True, "skipped": False})
    r = client.post("/api/presets/preview", json={"name": "p1", "set": "local"}, headers=h)
    assert r.status_code == 200 and r.json()["strategies"][0]["name"] == "s"
    assert r.json()["validation_lua"]["skipped"] is True

    # ошибки _preview_preset
    monkeypatch.setattr(presets_router, "read_preset",
                        lambda name, set_id: {"name": name, "content": "x", "missing": ["a.txt", "b.txt"]})
    assert client.post("/api/presets/preview", json={"name": "p1"}, headers=h).status_code == 400
    monkeypatch.setattr(presets_router, "read_preset",
                        lambda name, set_id: (_ for _ in ()).throw(PresetError("bad")))
    assert client.post("/api/presets/preview", json={"name": "p1"}, headers=h).status_code == 400
    monkeypatch.setattr(presets_router, "read_preset",
                        lambda name, set_id: {"name": name, "content": "x", "missing": []})
    monkeypatch.setattr(presets_router, "convert_preset",
                        lambda data, name: (_ for _ in ()).throw(PresetError("conv fail")))
    assert client.post("/api/presets/preview", json={"name": "p1"}, headers=h).status_code == 400
    monkeypatch.setattr(presets_router, "convert_preset",
                        lambda data, name: {"global_lines": [], "ports": {"tcp": "443", "udp": ""},
                                            "strategies": [{"name": "s", "lines": ["--filter-tcp=443"]}]})
    from app.strategies import serialize_strategy_set as real_serialize
    monkeypatch.setattr(presets_router, "serialize_strategy_set",
                        lambda s: (_ for _ in ()).throw(StrategyError("ser fail")))
    assert client.post("/api/presets/preview", json={"name": "p1"}, headers=h).status_code == 400
    monkeypatch.setattr(presets_router, "serialize_strategy_set", real_serialize)

    # apply: _preview_preset и _apply_strategy_set замоканы
    monkeypatch.setattr(presets_router, "_preview_preset", lambda name, set_id="local": dict(PREVIEW))
    applied = {}
    monkeypatch.setattr(presets_router, "_apply_strategy_set",
                        lambda *args, **kwargs: applied.update(args=args, kwargs=kwargs) or {"ok": True, "changed": True})
    r = client.post("/api/presets/apply", json={"name": "p1", "set": "local", "restart": True}, headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["preset"] == "local/p1" and body["ok"] is True and body["changed"] is True
    assert applied["kwargs"]["active_preset"] == "local/p1"
    assert applied["kwargs"]["validate_lua"] is True

    # переопределение _validate_import_preset: dry-run ошибка/не ok
    monkeypatch.setattr(main.dry_run, "validate",
                        lambda g, opts: (_ for _ in ()).throw(DryRunError("dry fail")))
    with pytest.raises(PresetError, match="dry-run"):
        presets_router._validate_import_preset("p1", "--filter-tcp=443\n")
    monkeypatch.setattr(main.dry_run, "validate", lambda g, opts: {"ok": False, "output": "nfqws2 error"})
    with pytest.raises(PresetError, match="nfqws2"):
        presets_router._validate_import_preset("p1", "--filter-tcp=443\n")
    monkeypatch.setattr(main.dry_run, "validate", lambda g, opts: {"ok": True})
    presets_router._validate_import_preset("p1", "--filter-tcp=443\n")
    monkeypatch.setattr(presets_router, "convert_preset",
                        lambda data, name: (_ for _ in ()).throw(PresetError("conv fail")))
    with pytest.raises(PresetError, match="конвертация"):
        presets_router._validate_import_preset("p1", "x")

    # import: успех и ошибка
    monkeypatch.setattr(presets_router, "convert_preset",
                        lambda data, name: {"global_lines": [], "strategies": [], "ports": {}})
    monkeypatch.setattr(presets_router, "import_zip",
                        lambda *a, **k: {"imported": 1, "set": k.get("set_id", "local")})
    r = client.post("/api/presets/import", files={"file": ("p.zip", b"PK", "application/zip")}, headers=h)
    assert r.status_code == 200 and r.json()["imported"] == 1
    r = client.post("/api/presets/import/stream", files={"file": ("p.zip", b"PK", "application/zip")}, headers=h)
    last = json.loads(r.text.strip().splitlines()[-1])
    assert last["type"] == "result" and last["data"]["imported"] == 1
    monkeypatch.setattr(presets_router, "import_zip",
                        lambda *a, **k: (_ for _ in ()).throw(PresetError("zip fail")))
    assert client.post("/api/presets/import",
                       files={"file": ("p.zip", b"PK", "application/zip")}, headers=h).status_code == 400
    r = client.post("/api/presets/import/stream", files={"file": ("p.zip", b"PK", "application/zip")}, headers=h)
    last = json.loads(r.text.strip().splitlines()[-1])
    assert last == {"type": "error", "message": "zip fail"}
