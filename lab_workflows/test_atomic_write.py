"""atomic_write：同目录临时文件 + 替换；覆盖/不覆盖、失败不留半截文件、Windows 占用重试。"""

import os

import numpy as np
import pytest
import yaml

from lab_workflows import common
from lab_workflows.common import atomic_write


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(common.time, "sleep", lambda _seconds: None)


def _leftovers(directory):
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".tmp"))


def test_bytes_content_is_written_and_no_temporary_remains(tmp_path):
    path = tmp_path / "a.bin"
    assert atomic_write(path, b"\x00\x01payload") == path
    assert path.read_bytes() == b"\x00\x01payload"
    assert _leftovers(tmp_path) == []


def test_text_content_matches_path_write_text(tmp_path):
    reference = tmp_path / "reference.yaml"
    reference.write_text("a: 1\nb: 中文\n", encoding="utf-8")
    path = tmp_path / "out.yaml"
    atomic_write(path, "a: 1\nb: 中文\n")
    assert path.read_bytes() == reference.read_bytes()


def test_text_newline_argument_is_honoured(tmp_path):
    path = tmp_path / "out.txt"
    atomic_write(path, "x\ny\n", newline="")
    assert path.read_bytes() == b"x\ny\n"


def test_callable_writer_gets_binary_stream(tmp_path):
    path = tmp_path / "data.npz"
    atomic_write(path, lambda stream: np.savez(stream, x=np.arange(4)))
    with np.load(path) as data:
        assert data["x"].tolist() == [0, 1, 2, 3]


def test_callable_writer_gets_text_stream_when_requested(tmp_path):
    path = tmp_path / "config.yaml"
    atomic_write(path, lambda stream: yaml.safe_dump({"键": 1}, stream, allow_unicode=True), text=True)
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == {"键": 1}


def test_overwrite_replaces_existing_file(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("old", encoding="utf-8")
    atomic_write(path, "new")
    assert path.read_text(encoding="utf-8") == "new"


def test_exclusive_write_refuses_existing_file_and_keeps_it(tmp_path):
    path = tmp_path / "frame.npz"
    path.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        atomic_write(path, b"replacement", overwrite=False)
    assert path.read_bytes() == b"original"
    assert _leftovers(tmp_path) == []


def test_exclusive_write_creates_missing_file(tmp_path):
    path = tmp_path / "frame.npz"
    atomic_write(path, b"frame", overwrite=False)
    assert path.read_bytes() == b"frame"
    assert _leftovers(tmp_path) == []


def test_writer_failure_keeps_original_and_removes_temporary(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("old", encoding="utf-8")

    def broken(stream):
        stream.write(b"half")
        raise RuntimeError("序列化失败")

    with pytest.raises(RuntimeError, match="序列化失败"):
        atomic_write(path, broken)
    assert path.read_text(encoding="utf-8") == "old"
    assert _leftovers(tmp_path) == []


def test_locked_target_is_retried_then_replaced(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    real_replace, calls = os.replace, []

    def flaky_replace(source, target):
        calls.append(target)
        if len(calls) < 3:
            raise PermissionError("目标被占用")
        real_replace(source, target)

    monkeypatch.setattr(common.os, "replace", flaky_replace)
    atomic_write(path, "{}")
    assert path.read_text(encoding="utf-8") == "{}" and len(calls) == 3
    assert _leftovers(tmp_path) == []


def test_persistently_locked_target_raises_and_cleans_up(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text("old", encoding="utf-8")

    def locked(source, target):
        raise PermissionError("目标被占用")

    monkeypatch.setattr(common.os, "replace", locked)
    with pytest.raises(PermissionError):
        atomic_write(path, "new")
    assert path.read_text(encoding="utf-8") == "old"
    assert _leftovers(tmp_path) == []


@pytest.mark.parametrize("fsync", [True, False])
def test_fsync_is_optional(tmp_path, monkeypatch, fsync):
    synced = []
    monkeypatch.setattr(common.os, "fsync", lambda fd: synced.append(fd))
    atomic_write(tmp_path / "a.bin", b"x", fsync=fsync)
    assert bool(synced) is fsync
