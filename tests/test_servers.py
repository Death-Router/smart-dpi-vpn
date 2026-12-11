import subprocess

import pytest

from app.servers import ServersError, ServersManager


class FakePremium:
    def account(self):
        return {
            "countries": [
                {"code": "at", "name": "Austria", "protocols": ["awg"]},
                {"code": "fr", "name": "France", "protocols": ["awg"]},
            ]
        }


class FakeControl:
    def __init__(self, rc=0, out="активен fr (слот spare), handshake есть"):
        self.rc = rc
        self.out = out
        self.calls = []

    def run_host(self, tool, args, timeout=None):
        self.calls.append((tool, list(args)))
        return subprocess.CompletedProcess(args, self.rc, self.out, "")


def manager(tmp_path, control=None):
    return ServersManager(control or FakeControl(), FakePremium(), host_root=tmp_path)


def test_list_empty_state(tmp_path):
    data = manager(tmp_path).list_servers()
    assert data["active"] is None
    assert [s["code"] for s in data["servers"]] == ["at", "fr"]
    assert [s["name"] for s in data["servers"]] == ["Австрия", "Франция"]
    assert all(s["status"] == "unknown" for s in data["servers"])


def test_list_reads_status_and_active(tmp_path):
    mgr = manager(tmp_path)
    mgr.state.mkdir(parents=True, exist_ok=True)
    (mgr.state / "active_country").write_text("fr\n")
    (mgr.state / "status-fr").write_text("ok 100\n")
    (mgr.state / "status-at").write_text("fail 200\n")
    (mgr.state / "favorites").write_text("fr\n")
    data = mgr.list_servers()
    assert data["active"] == "fr"
    by_code = {s["code"]: s for s in data["servers"]}
    assert by_code["fr"]["status"] == "ok"
    assert by_code["fr"]["active"] is True
    assert by_code["at"]["status"] == "fail"
    assert by_code["fr"]["favorite"] is True


def test_favorite_toggle(tmp_path):
    mgr = manager(tmp_path)
    assert mgr.set_favorite("at", True)["favorites"] == ["at"]
    assert mgr.set_favorite("fr", True)["favorites"] == ["at", "fr"]
    assert mgr.set_favorite("at", False)["favorites"] == ["fr"]


def test_connect_rejects_unknown_country(tmp_path):
    mgr = manager(tmp_path)
    with pytest.raises(ServersError):
        mgr.connect("zz")
    with pytest.raises(ServersError):
        mgr.connect("../etc")


def test_connect_runs_switch(tmp_path):
    control = FakeControl()
    mgr = manager(tmp_path, control)
    data = mgr.connect("fr")
    assert data["ok"] is True
    assert control.calls == [("bash", ["/usr/local/sbin/premium-switch.sh", "fr"])]


def test_connect_reports_failure(tmp_path):
    mgr = manager(tmp_path, FakeControl(rc=4, out="fr: handshake нет"))
    with pytest.raises(ServersError) as exc:
        mgr.connect("fr")
    assert "handshake" in str(exc.value)


def test_premium_error_in_list(tmp_path):
    class Broken:
        def account(self):
            raise RuntimeError("нет ключа")

    mgr = ServersManager(FakeControl(), Broken(), host_root=tmp_path)
    data = mgr.list_servers()
    assert data["servers"] == []
    assert "нет ключа" in data["error"]

