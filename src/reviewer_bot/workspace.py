"""A throwaway checkout of the PR head for Claude to read and run tests in.

We add a detached `git worktree` to your existing clone, so your branch, your
working tree and any running dev server are left alone, and we symlink the
clone's node_modules so tests run without a fresh install."""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

from . import compat
from .config import Config

log = logging.getLogger(__name__)

# Parallel reviews of PRs in the same repo share one clone; git takes locks on
# fetch and worktree add/remove, so those steps run one at a time per clone.
_clone_locks: dict[str, threading.Lock] = {}
_registry_lock = threading.Lock()


def _clone_lock(path: Path) -> threading.Lock:
    with _registry_lock:
        return _clone_locks.setdefault(str(path), threading.Lock())


SKIP_DIRS = {".git", "node_modules", ".turbo", ".next", "dist", "build", ".sst", "coverage"}
NODE_MODULES_DEPTH = 4


def _git(cwd: Path, *args: str, timeout: int = 600) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=timeout, **compat.TEXT)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])} in {cwd} failed: {proc.stderr.strip()[:1500]}")
    return proc.stdout


def _origin_matches(clone: Path, repo: str) -> bool:
    try:
        url = _git(clone, "remote", "get-url", "origin").strip().lower()
    except RuntimeError:
        return False
    return url.removesuffix(".git").endswith(repo.lower())


def base_clone(cfg: Config, gh_bin: str, repo: str) -> Path:
    """Your clone of `repo` if there is one, otherwise a blobless clone of our own."""
    name = repo.split("/")[-1]
    override = cfg.repo(repo).checkout
    candidates = [Path(override).expanduser()] if override else []
    candidates.append(cfg.checkouts_root / name)
    for c in candidates:
        if (c / ".git").exists() and _origin_matches(c, repo):
            return c
    own = cfg.clones_dir / repo.replace("/", "__")
    if not (own / ".git").exists():
        own.parent.mkdir(parents=True, exist_ok=True)
        log.info("cloning %s into %s", repo, own)
        subprocess.run(
            [*compat.command(gh_bin), "repo", "clone", repo, str(own), "--", "--filter=blob:none"],
            check=True,
            capture_output=True,
            timeout=1800,
            **compat.TEXT,
        )
    return own


def local_diff(cfg: Config, gh_bin: str, repo: str, number: int, base_ref: str) -> str:
    """The PR's diff computed from your clone: `git diff origin/<base>...<head>`.

    Used when GitHub refuses the diff (HTTP 406 past ~20,000 lines or 300
    files). It's the same merge-base diff GitHub shows."""
    with _registry_lock:
        clone = base_clone(cfg, gh_bin, repo)
    with _clone_lock(clone):
        _git(clone, "fetch", "--quiet", "origin", f"pull/{number}/head", base_ref, timeout=1800)
        head = _git(clone, "rev-parse", "FETCH_HEAD").strip()
        return _git(clone, "diff", f"origin/{base_ref}...{head}", timeout=600)


# Where a clone keeps node_modules, found once per clone per run: walking a
# big monorepo is the slowest local step of a review.
_nm_cache: dict[str, list[Path]] = {}


def _node_modules_dirs(src_root: Path) -> list[Path]:
    key = str(src_root)
    with _registry_lock:
        if key in _nm_cache:
            return _nm_cache[key]
    found: list[Path] = []
    for dirpath, dirnames, _ in os.walk(src_root):
        rel = Path(dirpath).relative_to(src_root)
        if len(rel.parts) > NODE_MODULES_DEPTH:
            dirnames[:] = []
            continue
        if "node_modules" in dirnames:
            found.append(rel)
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
    with _registry_lock:
        _nm_cache[key] = found
    return found


def deps_installed(clone: Path) -> bool:
    """Can tests run from this clone? Node projects need node_modules, Python
    ones a virtualenv; a repo with neither manifest counts as ready."""
    node = (clone / "package.json").exists()
    python = any((clone / f).exists() for f in ("pyproject.toml", "requirements.txt", "setup.py"))
    if node and not (clone / "node_modules").is_dir():
        return False
    has_venv = any((clone / v).is_dir() for v in (".venv", "venv", ".tox"))
    return node or not python or has_venv


def repo_ready(cfg: Config, repo: str) -> bool:
    """Your own clone of `repo` exists and has its dependencies installed. Never
    clones anything (that would cost minutes just to answer the question)."""
    name = repo.split("/")[-1]
    override = cfg.repo(repo).checkout
    for c in ([Path(override).expanduser()] if override else []) + [cfg.checkouts_root / name]:
        if (c / ".git").exists() and _origin_matches(c, repo):
            return deps_installed(c)
    return False


def _link_node_modules(src_root: Path, dst_root: Path) -> list[Path]:
    linked: list[Path] = []
    for rel in _node_modules_dirs(src_root):
        dst_parent = dst_root / rel
        dst = dst_parent / "node_modules"
        if dst_parent.is_dir() and not dst.exists():
            compat.link_dir(src_root / rel / "node_modules", dst)
            linked.append(dst)
    return linked


def open_worktree(cfg: Config, gh_bin: str, repo: str, number: int, sha: str, base_ref: str) -> Path:
    """A worktree that outlives this process (routines: `next` opens it, `submit`
    closes it). No node_modules links: routines run tests via CI."""
    with _registry_lock:
        clone = base_clone(cfg, gh_bin, repo)
    path = cfg.worktrees_dir / f"{repo.replace('/', '__')}-pr{number}"
    with _clone_lock(clone):
        _git(clone, "fetch", "--quiet", "origin", f"pull/{number}/head", base_ref, timeout=1800)
        if path.exists():
            _remove(clone, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        _git(clone, "worktree", "add", "--detach", str(path), sha)
    return path


def close_worktree(cfg: Config, gh_bin: str, repo: str, path: Path) -> None:
    with _registry_lock:
        clone = base_clone(cfg, gh_bin, repo)
    with _clone_lock(clone):
        _remove(clone, path)


@contextlib.contextmanager
def pr_checkout(cfg: Config, gh_bin: str, repo: str, number: int, sha: str, base_ref: str) -> Iterator[Path]:
    with _registry_lock:
        clone = base_clone(cfg, gh_bin, repo)
    lock = _clone_lock(clone)
    path = cfg.worktrees_dir / f"{repo.replace('/', '__')}-pr{number}"
    with lock:
        # The base branch too, so Claude can check whether a failing test also
        # fails without the PR (origin/<base_ref>).
        _git(clone, "fetch", "--quiet", "origin", f"pull/{number}/head", base_ref, timeout=1800)
        if path.exists():
            _remove(clone, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        _git(clone, "worktree", "add", "--detach", str(path), sha)
    links: list[Path] = []
    try:
        if cfg.repo(repo).link_node_modules:
            links = _link_node_modules(clone, path)
            log.info("linked %d node_modules dirs into %s", len(links), path)
        yield path
    finally:
        # Unlink first: a recursive delete must never follow a link (or a
        # Windows junction) into your real node_modules.
        for link in links:
            compat.unlink_dir(link)
        with lock:
            _remove(clone, path)


def _remove(clone: Path, path: Path) -> None:
    try:
        _git(clone, "worktree", "remove", "--force", str(path))
    except RuntimeError as e:
        log.warning("worktree remove failed (%s); deleting directory", e)
        shutil.rmtree(path, ignore_errors=True)
        with contextlib.suppress(RuntimeError):
            _git(clone, "worktree", "prune")
