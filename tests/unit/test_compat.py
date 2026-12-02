import sys

import pytest

from reviewer_bot import compat


def test_py_scripts_run_under_this_interpreter():
    assert compat.command("fake.py") == [sys.executable, "fake.py"]


def test_binaries_resolve_through_path():
    assert compat.command("git")[0].lower().endswith(("git", "git.exe"))
    assert compat.command("surely-not-installed-xyz") == ["surely-not-installed-xyz"]


def test_file_lock_is_exclusive_and_reusable(tmp_path):
    p = tmp_path / "x.lock"
    with compat.FileLock(p):
        with pytest.raises(compat.LockHeld):
            compat.FileLock(p).acquire()
    with compat.FileLock(p):
        pass


def test_link_and_unlink_never_touch_the_target(tmp_path):
    target = tmp_path / "real_node_modules"
    (target / "dep").mkdir(parents=True)
    (target / "dep" / "i.js").write_text("1")
    link = tmp_path / "wt" / "node_modules"
    link.parent.mkdir()
    compat.link_dir(target, link)
    assert (link / "dep" / "i.js").read_text() == "1"
    compat.unlink_dir(link)
    assert not link.exists()
    assert (target / "dep" / "i.js").exists()


def test_notify_never_raises(monkeypatch):
    monkeypatch.setattr(compat.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no")))
    compat.notify("t", 'quote " and \\ backslash')
