"""Интеграционные тесты SQLite v4 в API пресетов, списков и стратегий."""
from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient

from app import db_store, main
from app import lists as lists_mod
from app import presets as preset_mod
from app.config_model import ConfigModel, encode_assignment
from app.config_store import ConfigStore
from app.db_migrate import migrate_presets
from app.presets import PresetError
from app.strategies import Strategy, StrategySet, serialize_strategy_set


def auth_header() -> dict:
    token = base64.b64encode(b"admin:test-password-123").decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture()
def db_env(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    for sub in ("lua", "bin", "lists", "presets/local", "managed"):
        (data_root / sub).mkdir(parents=True)
    lua_file = data_root / "lua" / "common.lua"
    lua_file.write_bytes(b"-- test lua\n")
    fake_bin = data_root / "bin" / "fake_tls.bin"
    fake_bin.write_bytes(b"FAKE-TLS")
    host_file = data_root / "lists" / "test-host.txt"
    host_file.write_bytes(b"# hosts\r\nexample.com\r\n")
    ipset_file = data_root / "lists" / "ipset-test.txt"
    ipset_file.write_bytes(b"1.1.1.1\n10.0.0.0/8\n")

    (data_root / "presets" / "local" / "Alpha.txt").write_text(
        "ALPHA_PRESET", encoding="utf-8"
    )
    (data_root / "presets" / "local" / "Beta.txt").write_text(
        "BETA_PRESET", encoding="utf-8"
    )
    (data_root / "managed" / "state.json").write_text(
        json.dumps({"active": "local/Alpha"}), encoding="utf-8"
    )

    def fake_convert(data: bytes, _name: str) -> dict:
        raw = data.decode("utf-8")
        if raw.startswith("ALPHA"):
            return {
                "global_lines": [
                    f"--lua-init=@{lua_file}", "--ctrack-disable=0",
                ],
                "strategies": [{
                    "name": "Alpha",
                    "lines": [
                        f"--hostlist={host_file}",
                        "--lua-desync=fake:repeats=2",
                    ],
                }],
                "ports": {"tcp": "80,443", "udp": "443"},
                "report": "alpha report",
            }
        if raw.startswith("BETA"):
            return {
                "global_lines": [
                    f"--lua-init=@{lua_file}", "--ctrack-disable=0",
                ],
                "strategies": [{
                    "name": "Beta",
                    "lines": [
                        f"--hostlist={host_file}",
                        "--lua-desync=fake:repeats=3",
                    ],
                }],
                "ports": {"tcp": "443", "udp": ""},
                "report": "beta report",
            }
        if raw.startswith("GAMMA"):
            return {
                "global_lines": [f"--lua-init=@{lua_file}"],
                "strategies": [{
                    "name": "Gamma",
                    "lines": [
                        f"--hostlist={host_file}",
                        "--lua-desync=fake:repeats=4",
                    ],
                }],
                "ports": {"tcp": "8443", "udp": ""},
                "report": "gamma report",
            }
        raise PresetError("неизвестный тестовый пресет")

    monkeypatch.setattr(db_store, "DB_PATH", data_root / "zapret2.sqlite3")
    monkeypatch.setattr(db_store, "DATA_ROOT", data_root)
    monkeypatch.setattr(db_store, "MATERIALIZE_DIR", data_root / "current_strategy")
    monkeypatch.setattr(db_store, "convert_preset", fake_convert)
    monkeypatch.setattr(preset_mod, "DATA_ROOT", data_root)
    monkeypatch.setattr(preset_mod, "PRESETS_DIR", data_root / "presets")
    monkeypatch.setattr(preset_mod, "MANAGED_DIR", data_root / "managed")
    monkeypatch.setattr(preset_mod, "STATE_FILE", data_root / "managed" / "state.json")
    monkeypatch.setattr(preset_mod, "TRASH_DIR", data_root / "managed" / "trash")
    monkeypatch.setattr(lists_mod, "DATA_ROOT", data_root)
    monkeypatch.setattr(lists_mod, "LISTS_DIR", data_root / "lists")
    monkeypatch.setattr(lists_mod, "BACKUP_DIR", data_root / "lists" / ".backups")
    monkeypatch.setattr(lists_mod, "TRASH_DIR", data_root / "lists" / ".trash")

    seed_set = StrategySet(
        global_lines=[
            f"--lua-init=@{lua_file}", "--ctrack-disable=0",
        ],
        strategies=[Strategy("Alpha", [
            f"--hostlist={host_file}",
            "--lua-desync=fake:repeats=2",
        ])],
    )
    cfg_text = "\n".join([
        "FWTYPE=nftables",
        encode_assignment("NFQWS2_OPT", serialize_strategy_set(seed_set)),
        encode_assignment("NFQWS2_PORTS_TCP", "80,443"),
        encode_assignment("NFQWS2_PORTS_UDP", "443"),
    ]) + "\n"
    cfg_path = tmp_path / "zapret2.config"
    cfg_path.write_text(cfg_text, encoding="utf-8")
    report = migrate_presets(
        data_root=data_root,
        config_path=cfg_path,
        db_path=db_store.DB_PATH,
        replace=True,
        convert_fn=fake_convert,
        materialize_dir=db_store.MATERIALIZE_DIR,
    )
    assert report["errors"] == []
    assert report["compare"]["config_canonical_match"] is True

    monkeypatch.setattr(main, "config_store", ConfigStore(str(cfg_path)))
    calls: list[str] = []
    monkeypatch.setattr(
        main.dry_run, "validate",
        lambda g, opts: {"ok": True, "skipped": False, "label": "dry-run", "output": ""},
    )
    monkeypatch.setattr(
        main.dry_run, "validate_lua",
        lambda g: {"ok": True, "skipped": False, "label": "lua-init", "output": ""},
    )
    monkeypatch.setattr(
        main.control, "action",
        lambda action: calls.append(action) or {"ok": True, "state": "active"},
    )
    return {
        "data_root": data_root,
        "cfg_path": cfg_path,
        "lua_file": lua_file,
        "fake_bin": fake_bin,
        "host_file": host_file,
        "ipset_file": ipset_file,
        "calls": calls,
    }


@pytest.fixture()
def client(db_env):
    with TestClient(main.app) as test_client:
        yield test_client


def test_presets_api_uses_sqlite(db_env, client):
    h = auth_header()
    listing = client.get("/api/presets", headers=h)
    assert listing.status_code == 200
    data = listing.json()
    assert data["backend"] == "sqlite"
    assert data["active"] == "local/Alpha"
    assert [p["name"] for p in data["presets"]] == ["Alpha", "Beta"]
    assert all(p["assets_ok"] for p in data["presets"])
    assert data["sets"][0]["id"] == "local"
    assert data["sets"][0]["count"] == 2

    read = client.get("/api/presets/Alpha?set=local", headers=h)
    assert read.status_code == 200
    info = read.json()
    assert info["content"] == "ALPHA_PRESET"
    assert info["missing"] == []
    assert info["strategies"] == 1
    assert info["meta"]["backend"] == "sqlite"

    preview = client.post(
        "/api/presets/preview", json={"name": "Beta", "set": "local"}, headers=h
    )
    assert preview.status_code == 200
    prev = preview.json()
    assert prev["strategies"][0]["name"] == "Beta"
    assert prev["ports"] == {"tcp": "443", "udp": ""}
    assert prev["report"] == "beta report"
    assert prev["validation_lua"]["skipped"] is True
    assert prev["backend"] == "sqlite"

    saved = client.put(
        "/api/presets/Beta?set=local",
        json={"content": "GAMMA_PRESET"},
        headers=h,
    )
    assert saved.status_code == 200
    assert saved.json()["content"] == "GAMMA_PRESET"
    assert saved.json()["strategies"] == 1
    # DB — единственный источник: legacy-файл на диске не меняется.
    assert (db_env["data_root"] / "presets" / "local" / "Beta.txt").read_text(
        encoding="utf-8"
    ) == "BETA_PRESET"

    copied = client.post(
        "/api/presets/copy",
        json={"name": "Alpha", "new_name": "Gamma", "set": "local"},
        headers=h,
    )
    assert copied.status_code == 200
    assert copied.json()["name"] == "Gamma"
    assert copied.json()["content"] == "ALPHA_PRESET"

    deleted = client.delete("/api/presets/Gamma?set=local", headers=h)
    assert deleted.status_code == 200
    assert client.get("/api/presets/Gamma?set=local", headers=h).status_code == 404
    names = [p["name"] for p in client.get("/api/presets", headers=h).json()["presets"]]
    assert "Gamma" not in names


def test_lists_api_uses_dictionary_tables(db_env, client):
    h = auth_header()
    index = client.get("/api/lists", headers=h)
    assert index.status_code == 200
    data = index.json()
    assert data["backend"] == "sqlite"
    names = [item["name"] for item in data["lists"]]
    assert names == ["ipset-test.txt", "test-host.txt"]

    read = client.get("/api/lists/test-host.txt", headers=h)
    assert read.status_code == 200
    assert read.json()["content"] == "# hosts\r\nexample.com\r\n"
    assert read.json()["type"] == "hostlist"
    assert read.json()["backend"] == "sqlite"

    saved = client.put(
        "/api/lists/test-host.txt",
        json={"content": "# hosts\nexample.com\nexample.org\n"},
        headers=h,
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["changed"] is True
    assert body["lines"] == 3
    assert "example.org" in body["content"]
    assert body["validation"]["ok"] is True
    # current_strategy обновлён материализацией из БД
    materialized = db_env["data_root"] / "current_strategy" / "lists" / "test-host.txt"
    assert materialized.read_text(encoding="utf-8") == body["content"]

    created = client.post(
        "/api/lists",
        json={"name": "new-list.txt", "content": "new.example\n"},
        headers=h,
    )
    assert created.status_code == 200
    assert created.json()["name"] == "new-list.txt"
    copied = client.post(
        "/api/lists/copy",
        json={"name": "new-list.txt", "new_name": "copy-list.txt"},
        headers=h,
    )
    assert copied.status_code == 200
    assert copied.json()["name"] == "copy-list.txt"
    deleted = client.delete("/api/lists/copy-list.txt", headers=h)
    assert deleted.status_code == 200
    assert client.get("/api/lists/copy-list.txt", headers=h).status_code == 404

    invalid = client.put(
        "/api/lists/test-host.txt",
        json={"content": "not a domain!\n"},
        headers=h,
    )
    assert invalid.status_code == 400


def test_preset_apply_materializes_and_switches_active(db_env, client):
    h = auth_header()
    applied = client.post(
        "/api/presets/apply",
        json={"name": "Beta", "set": "local", "restart": True},
        headers=h,
    )
    assert applied.status_code == 200
    data = applied.json()
    assert data["preset"] == "local/Beta"
    assert data["ok"] is True
    assert data["changed"] is True
    assert data["backend"] == "sqlite"
    assert data["status"] == {"ok": True, "state": "active"}
    assert db_env["calls"] == ["restart"]

    cfg = ConfigModel(db_env["cfg_path"].read_text(encoding="utf-8"))
    opt = cfg.by_name["NFQWS2_OPT"].value
    assert "--lua-init=@" in opt
    opt_posix = opt.replace("\\", "/")
    assert "current_strategy" in opt_posix
    assert "current_strategy/lists/test-host.txt" in opt_posix
    assert "repeats=3" in opt
    assert "--name=Beta" in opt

    listing = client.get("/api/presets", headers=h).json()
    assert listing["active"] == "local/Beta"
    assert next(p for p in listing["presets"] if p["name"] == "Beta")["active"] is True

    # Повторное применение не меняет конфиг.
    again = client.post(
        "/api/presets/apply",
        json={"name": "Beta", "set": "local", "restart": False},
        headers=h,
    )
    assert again.status_code == 200
    assert again.json()["changed"] is False


def test_sync_from_files_adds_new_preset_and_list(db_env, client):
    h = auth_header()
    data_root = db_env["data_root"]
    (data_root / "lists" / "new-list.txt").write_bytes(
        b"new.example.org\n"
    )
    (data_root / "presets" / "local" / "Gamma.txt").write_text(
        "GAMMA_PRESET", encoding="utf-8"
    )
    result = db_store.sync_from_files(preset_set="local")
    assert result["assets"]["target_list_files_updated"] == 1
    assert result["presets"]["new"] == 1
    assert result["presets"]["errors"] == []

    names = [
        item["name"]
        for item in client.get("/api/presets", headers=h).json()["presets"]
    ]
    assert "Gamma" in names
    assert names == ["Alpha", "Beta", "Gamma"]

    list_names = [
        item["name"] for item in client.get("/api/lists", headers=h).json()["lists"]
    ]
    assert "new-list.txt" in list_names
    read = client.get("/api/lists/new-list.txt", headers=h)
    assert read.status_code == 200
    assert read.json()["content"] == "new.example.org\n"


def test_strategies_put_syncs_db_and_rolls_back_on_missing_asset(db_env, client):
    h = auth_header()
    # Успешное сохранение новых стратегий через SQLite.
    body = {
        "strategies": [{
            "name": "Custom",
            "lines": [
                f"--hostlist={db_env['host_file']}",
                "--filter-tcp=8443",
                "--lua-desync=fake:repeats=5",
            ],
        }],
        "ports": {"tcp": "6443", "udp": "443"},
        "merge_ports": False,
        "restart": False,
        "validate": True,
    }
    saved = client.put("/api/strategies", json=body, headers=h)
    assert saved.status_code == 200
    saved_data = saved.json()
    assert saved_data["changed"] is True
    assert saved_data["backend"] == "sqlite"
    assert "current_strategy" in db_env["cfg_path"].read_text(encoding="utf-8")
    assert "NFQWS2_PORTS_TCP=6443" in db_env["cfg_path"].read_text(encoding="utf-8")
    # Активный пресет сброшен при ручном изменении стратегий.
    assert client.get("/api/presets", headers=h).json()["active"] is None

    cfg_before = db_env["cfg_path"].read_text(encoding="utf-8")
    bad = {
        "strategies": [{
            "name": "Broken",
            "lines": [
                "--hostlist=/var/lib/zapret2/lists/does-not-exist.txt",
                "--filter-tcp=443",
            ],
        }],
        "ports": {"tcp": "443", "udp": ""},
        "merge_ports": False,
        "restart": False,
        "validate": False,
    }
    failed = client.put("/api/strategies", json=bad, headers=h)
    assert failed.status_code == 400
    assert "Материализация" in failed.json()["detail"]
    assert db_env["cfg_path"].read_text(encoding="utf-8") == cfg_before
    # В БД остался рабочий набор Custom.
    import sqlite3
    conn = sqlite3.connect(db_store.DB_PATH)
    try:
        names = [
            row[0] for row in conn.execute(
                "SELECT profile_name FROM working_strategies ORDER BY position"
            )
        ]
        assert names == ["Custom"]
    finally:
        conn.close()
