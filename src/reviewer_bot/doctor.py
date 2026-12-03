"""`reviewer-bot doctor` and `reviewer-bot init`: get a teammate from clone to
first review."""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import compat
from . import config as config_mod


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fix: str = ""
    warn_only: bool = False


def _run(cmd: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=30, **compat.TEXT)
        return p.returncode, (p.stdout or p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def checks(config_path: Path | None = None) -> list[Check]:
    out: list[Check] = []
    v = sys.version_info
    out.append(
        Check("Python", v >= (3, 12), f"{v.major}.{v.minor}.{v.micro}", "Install Python 3.12+ (uv does it for you).")
    )
    out.append(
        Check(
            "git",
            bool(shutil.which("git")),
            _run(["git", "--version"])[1] if shutil.which("git") else "not found",
            "Install git.",
        )
    )
    try:
        cfg = config_mod.load(config_path)
        local = config_mod.local_path(config_path)
        out.append(
            Check(
                "Configuration",
                True,
                "valid" + (f" · local overrides: {local.name}" if local.exists() else " · no config.local.toml"),
                "" if local.exists() else "Run `uv run reviewer-bot init`.",
                warn_only=not local.exists(),
            )
        )
        if not local.exists():
            out[-1].ok = False
    except config_mod.ConfigError as e:
        out.append(Check("Configuration", False, str(e), "Fix the key named above."))
        return out

    code, text = _run([*compat.command(cfg.gh_bin), "auth", "status"])
    login = _run([*compat.command(cfg.gh_bin), "api", "user", "-q", ".login"])[1] if code == 0 else ""
    out.append(
        Check(
            "GitHub CLI",
            code == 0 and bool(login),
            f"signed in as {login}" if login else text.splitlines()[0] if text else "not found",
            "Install gh (https://cli.github.com) and run `gh auth login`.",
        )
    )
    code, text = _run([*compat.command(cfg.claude.bin), "--version"])
    out.append(
        Check("Claude Code", code == 0, text or "not found", "Install Claude Code and run `claude` once to sign in.")
    )

    root = cfg.checkouts_root
    out.append(
        Check(
            "Clones folder",
            root.is_dir(),
            str(root),
            "Set checkouts_root in config.local.toml to where your clones live.",
        )
    )
    if root.is_dir():
        for name in sorted(cfg.repos):
            repo = name.split("/")[-1]
            has = (root / repo / ".git").exists()
            out.append(
                Check(
                    f"  clone: {repo}",
                    has,
                    str(root / repo) if has else "missing; it is cloned on first review",
                    "",
                    warn_only=True,
                )
            )
    for d in cfg.plugin_dirs:
        out.append(
            Check(
                "Plugin",
                (d / ".claude-plugin" / "plugin.json").exists(),
                str(d),
                "Restore the plugin folder from the repo.",
            )
        )
    try:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        probe = cfg.data_dir / ".write-test"
        probe.write_text("ok")
        probe.unlink()
        out.append(Check("Data folder", True, str(cfg.data_dir)))
    except OSError as e:
        out.append(Check("Data folder", False, str(e), "Point data_dir at a writable folder."))
    mode = "DRY RUN (nothing is posted)" if cfg.dry_run else "LIVE (posts reviews as you)"
    out.append(Check("Mode", True, mode))
    return out


def guess_checkouts_root(repo_names: list[str]) -> Path:
    """The folder that holds the most of the team's repos."""
    home = Path.home()
    candidates = [
        home / "Developer",
        home / "code",
        home / "src",
        home / "projects",
        home / "Projects",
        home / "repos",
        home / "git",
        home / "workspace",
    ]
    best, score = home / "Developer", -1
    for c in candidates:
        n = sum((c / r / ".git").exists() for r in repo_names)
        if n > score:
            best, score = c, n
    return best


def write_local(config_path: Path | None = None, force: bool = False) -> tuple[Path, bool]:
    path = config_mod.local_path(config_path)
    if path.exists() and not force:
        return path, False
    team = config_mod.load(config_path, use_local=False)
    root = guess_checkouts_root([n.split("/")[-1] for n in team.repos])
    home = Path.home()
    shown = "~/" + root.relative_to(home).as_posix() if root.is_relative_to(home) else root.as_posix()
    path.write_text(
        f"""# Personal overrides for reviewer-bot (gitignored). Values here win over config.toml.
# See config.local.example.toml and docs/CONFIGURATION.md for everything you can set.

# Where your clones live, as <checkouts_root>/<repo-name>.
checkouts_root = "{shown}"

[posting]
# The bot starts live: it posts reviews as you. To preview first, set this to
# true or start it with --dry-run; press m in the app to switch.
dry_run = false
""",
        encoding="utf-8",
    )
    return path, True
