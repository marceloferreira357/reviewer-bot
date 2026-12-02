"""Everything that differs between macOS, Linux and Windows lives here."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"

# Child processes print UTF-8 (Claude, gh, git). Without this, Windows decodes
# with the console code page and mangles or crashes on the first non-ASCII byte.
TEXT = {"text": True, "encoding": "utf-8", "errors": "replace"}


def command(bin_: str) -> list[str]:
    """argv prefix for a configured executable.

    Resolves through PATH with shutil.which, so npm's `claude.cmd` and
    `gh.exe` work on Windows without a shell. A `.py` path runs under this
    interpreter, which is how the integration tests plug in fake gh/claude."""
    if bin_.endswith(".py"):
        return [sys.executable, bin_]
    found = shutil.which(bin_)
    return [found or bin_]


class LockHeld(RuntimeError):
    pass


class FileLock:
    """Non-blocking, process-wide exclusive lock on a file (flock / msvcrt)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._fh = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+")
        try:
            if IS_WINDOWS:
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            fh.close()
            raise LockHeld(str(self.path)) from e
        self._fh = fh

    def release(self) -> None:
        if not self._fh:
            return
        try:
            if IS_WINDOWS:
                import msvcrt

                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh, fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def link_dir(target: Path, link: Path) -> None:
    """A directory link: a symlink, or a junction on Windows (no admin needed)."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if not IS_WINDOWS:
            raise
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def unlink_dir(link: Path) -> None:
    """Remove a link made by link_dir without touching what it points at."""
    if link.is_symlink():
        link.unlink()
    elif IS_WINDOWS and os.path.isjunction(link):  # py3.12+
        os.rmdir(link)


def copy_text(text: str) -> bool:
    """Put text on the system clipboard. Terminal.app ignores the OSC 52 escape
    Textual uses, so the app calls this too. Returns False if nothing worked."""
    if IS_MAC:
        candidates = [["pbcopy"]]
    elif IS_WINDOWS:
        candidates = [["clip"]]
    else:
        candidates = [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    for cmd in candidates:
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.run(cmd, input=text.encode("utf-16le" if IS_WINDOWS else "utf-8"), check=True, timeout=5)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def open_url(url: str) -> None:
    webbrowser.open(url)


def notify(title: str, message: str) -> None:
    """Best-effort OS notification. Never raises."""
    try:
        if IS_MAC:
            esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.run(
                ["osascript", "-e", f'display notification "{esc(message)}" with title "{esc(title)}"'],
                capture_output=True,
                timeout=5,
            )
        elif IS_WINDOWS:
            ps = (
                "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null;"
                "$t=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
                "$x=$t.GetElementsByTagName('text');$x.Item(0).AppendChild($t.CreateTextNode($env:RB_TITLE))>$null;"
                "$x.Item(1).AppendChild($t.CreateTextNode($env:RB_MSG))>$null;"
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('reviewer-bot').Show([Windows.UI.Notifications.ToastNotification]::new($t))"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                timeout=10,
                env={**os.environ, "RB_TITLE": title, "RB_MSG": message},
            )
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", title, message], capture_output=True, timeout=5)
    except Exception:
        pass
