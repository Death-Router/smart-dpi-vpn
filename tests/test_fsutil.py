import os

import pytest

from app import fsutil


def test_atomic_write_creates_file_with_mode(tmp_path):
    target = tmp_path / "nested" / "file.txt"
    fsutil.atomic_write_bytes(target, b"data", mode=0o600)
    assert target.read_bytes() == b"data"
    assert oct(target.stat().st_mode & 0o777) == "0o600"


def test_atomic_write_replaces_existing_content(tmp_path):
    target = tmp_path / "file.txt"
    target.write_bytes(b"old")
    fsutil.atomic_write_bytes(target, b"new")
    assert target.read_bytes() == b"new"


def test_failed_write_keeps_old_file_and_removes_temp(tmp_path, monkeypatch):
    target = tmp_path / "file.txt"
    target.write_bytes(b"old")

    def broken_replace(src, dst):
        raise OSError("disk gone")

    monkeypatch.setattr(os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk gone"):
        fsutil.atomic_write_bytes(target, b"new")
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["file.txt"]


def test_fsync_directory_error_branches(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(fsutil.os, "open",
                  lambda *_a, **_kw: (_ for _ in ()).throw(OSError("no dir")))
        fsutil._fsync_directory(tmp_path)

    with monkeypatch.context() as m:
        m.setattr(fsutil.os, "fsync",
                  lambda *_a, **_kw: (_ for _ in ()).throw(OSError("fsync fail")))
        fsutil._fsync_directory(tmp_path)


def test_atomic_write_unlink_failure_is_swallowed(tmp_path, monkeypatch):
    target = tmp_path / "file.txt"
    target.write_bytes(b"old")
    with monkeypatch.context() as m:
        m.setattr(os, "replace",
                  lambda *_a: (_ for _ in ()).throw(OSError("disk gone")))
        m.setattr(fsutil.Path, "unlink",
                  lambda *_a, **_kw: (_ for _ in ()).throw(OSError("locked")))
        with pytest.raises(OSError, match="disk gone"):
            fsutil.atomic_write_bytes(target, b"new")
    assert target.read_bytes() == b"old"


def test_concurrent_atomic_writes_do_not_collide(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    target = tmp_path / "shared.txt"
    payloads = [f"payload-{i:04d}".encode() * 64 for i in range(40)]

    def worker(data: bytes) -> None:
        fsutil.atomic_write_bytes(target, data, mode=0o600)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, payloads))

    assert target.read_bytes() in payloads
    assert [p.name for p in tmp_path.iterdir()] == ["shared.txt"]
