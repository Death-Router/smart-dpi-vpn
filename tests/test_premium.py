import json
import subprocess

import pytest

from app.premium import PremiumError, PremiumManager


class FakeControl:
    def __init__(self, payload=None, rc=0, stderr=""):
        self.payload = payload
        self.rc = rc
        self.stderr = stderr
        self.calls = []

    def run_host(self, tool, args, timeout=None):
        self.calls.append((tool, list(args)))
        out = json.dumps(self.payload, ensure_ascii=False) if self.payload is not None else ""
        return subprocess.CompletedProcess(args, self.rc, out, self.stderr)


def account_payload():
    return {
        "ok": True,
        "devices": 7,
        "max_devices": 7,
        "subscription_end": "2027-05-26T15:31:53Z",
        "slots": [
            {"uuid": "7b0fd085-3d24-4b64-a1eb-769b51414630", "country": "nl",
             "type": "gateway_account", "last_downloaded": "2026-12-11T09:00:00Z",
             "os_version": "android"},
        ],
        "countries": [
            {"code": "at", "name": "Австрия", "protocols": ["awg"]},
            {"code": "nl", "name": "Нидерланды", "protocols": ["awg"]},
        ],
    }


def make_manager(tmp_path, control):
    return PremiumManager(control, host_root=tmp_path)


def test_status_without_key(tmp_path):
    manager = make_manager(tmp_path, FakeControl())
    data = manager.status()
    assert data == {"configured": False, "account": None, "error": None}


def test_save_rejects_non_vpn_key(tmp_path):
    manager = make_manager(tmp_path, FakeControl(account_payload()))
    with pytest.raises(PremiumError):
        manager.save_key("https://example.com/key")
    assert not manager.key_path.exists()


def test_save_rejects_empty_and_long(tmp_path):
    manager = make_manager(tmp_path, FakeControl(account_payload()))
    with pytest.raises(PremiumError):
        manager.save_key("   ")
    with pytest.raises(PremiumError):
        manager.save_key("vpn://" + "A" * 9000)


def test_freeze_blocks_all_gateway_requests(tmp_path):
    """freeze = стоп-кран: ни account, ни save_key не должны звать gateway."""
    control = FakeControl(account_payload())
    manager = make_manager(tmp_path, control)
    manager.key_path.parent.mkdir(parents=True, exist_ok=True)
    manager.key_path.write_text("vpn://AAAA_3icdY1\n", encoding="utf-8")
    freeze = tmp_path / "var/lib/amnezia/premium/freeze"
    freeze.parent.mkdir(parents=True, exist_ok=True)
    freeze.write_text("аккаунт Amnezia Premium ограничен", encoding="utf-8")

    with pytest.raises(PremiumError, match="freeze"):
        manager.account(refresh=True)
    with pytest.raises(PremiumError, match="freeze"):
        manager.save_key("vpn://AAAA_3icdY1")
    data = manager.status()
    assert data["configured"] is True
    assert data["account"] is None
    assert "freeze" in (data["error"] or "")
    assert control.calls == [], "при freeze не должно быть запусков premium_fetch"


def test_save_writes_key_and_returns_account(tmp_path):
    control = FakeControl(account_payload())
    manager = make_manager(tmp_path, control)
    data = manager.save_key("vpn://AAAA_3icdY1")
    assert data["devices"] == 7
    assert [c["code"] for c in data["countries"]] == ["at", "nl"]
    assert data["max_devices"] == 7
    assert manager.key_path.read_text(encoding="utf-8").strip() == "vpn://AAAA_3icdY1"
    assert oct(manager.key_path.stat().st_mode & 0o777) == "0o600"
    assert control.calls and control.calls[-1][0] == "python3"
    assert "account" in control.calls[-1][1]


def test_save_keeps_old_key_on_gateway_error(tmp_path):
    manager = make_manager(tmp_path, FakeControl(account_payload()))
    manager.save_key("vpn://OLD")
    manager._cache = None  # сброс кэша, чтобы ошибка была видна
    bad = FakeControl({"ok": False, "status": 409, "message": "limit exceeded"}, rc=2)
    manager.control = bad
    with pytest.raises(PremiumError):
        manager.save_key("vpn://NEW")
    assert manager.key_path.read_text(encoding="utf-8").strip() == "vpn://OLD"


def test_status_reports_gateway_error(tmp_path):
    manager = make_manager(tmp_path, FakeControl())
    manager.key_path.parent.mkdir(parents=True, exist_ok=True)
    manager.key_path.write_text("vpn://X", encoding="utf-8")
    manager.control = FakeControl({"ok": False, "message": "bad key"}, rc=2)
    data = manager.status()
    assert data["configured"] is True
    assert data["account"] is None
    assert "bad key" in data["error"]
