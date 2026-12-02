"""reviewer-bot plugins: customise the bot without forking it.

A plugin is a folder found in the configured plugin paths (default: `plugins/`
in the repo for the team, and `~/.config/reviewer-bot/plugins/` for you):

    my-plugin/
      plugin.toml        name, description, version, enabled = true
      config.toml        optional: any config fragment, merged into the bot's
                         ([[skills]] are appended; tables merge key by key)
      skills/<x>/SKILL.md      optional: Claude review agents. The folder is a
      .claude-plugin/plugin.json  Claude Code plugin, loaded into every review
      hooks.py           optional: Python hooks (see HOOKS)

A failing hook is logged and skipped. It never breaks a review.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

log = logging.getLogger(__name__)

# name -> what it receives and returns. Hooks run in plugin load order; each
# transforming hook receives the previous one's result.
HOOKS: dict[str, str] = {
    "filter_prs": "(prs: list[dict], ctx) -> list[dict]  drop or reorder PRs before they're tracked",
    "plan_tests": "(plan: TestPlan, ctx) -> TestPlan      add or remove test kinds for a PR",
    "select_skills": "(skills: list[SkillConfig], ctx) -> list[SkillConfig]  choose the agents for a PR",
    "prompt_extra": "(ctx) -> str                          text added to the orchestrator prompt",
    "verdict": "(verdict: Verdict, output: dict, ctx) -> Verdict  change the decision",
    "before_post": "(payload: dict, ctx) -> dict          edit the GitHub review before it's posted",
    "after_review": "(result: dict, ctx) -> None           react: notify, export, log, …",
    "actions": "() -> list[Action]                       keyboard actions added to the app",
}


@dataclass
class Action:
    """A key in the app that runs plugin code on the selected PR.

    `run(pr, review, app)` gets the PR row, its last review row (or None) and a
    small app API with notify(text), copy(text, what) and open_url(url)."""

    key: str
    description: str
    run: Callable[[Any, Any, Any], None]
    plugin: str = ""


@dataclass
class Plugin:
    name: str
    path: Path
    description: str = ""
    version: str = ""
    enabled: bool = True
    config: dict = field(default_factory=dict)
    module: ModuleType | None = None
    claude_plugin: bool = False
    error: str = ""

    @property
    def hooks(self) -> list[str]:
        """Hooks hooks.py defines: from the loaded module, or read statically
        (without running it) for a disabled plugin."""
        if self.module is not None:
            return [h for h in HOOKS if callable(getattr(self.module, h, None))]
        hooks_file = self.path / "hooks.py"
        if not hooks_file.exists():
            return []
        import ast

        try:
            tree = ast.parse(hooks_file.read_text(encoding="utf-8"))
        except SyntaxError:
            return []
        names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        return [h for h in HOOKS if h in names]


def default_paths(project_root: Path) -> list[Path]:
    return [project_root / "plugins", Path.home() / ".config" / "reviewer-bot" / "plugins"]


def discover(paths: list[Path]) -> list[Plugin]:
    """Every plugin folder under `paths`, sorted by name within each path."""
    found: list[Plugin] = []
    seen: set[str] = set()
    for base in paths:
        if not base.is_dir():
            continue
        for folder in sorted(p for p in base.iterdir() if p.is_dir() and (p / "plugin.toml").exists()):
            try:
                meta = tomllib.loads((folder / "plugin.toml").read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError) as e:
                found.append(Plugin(name=folder.name, path=folder, enabled=False, error=f"plugin.toml: {e}"))
                continue
            name = str(meta.get("name") or folder.name)
            if name in seen:  # the team's copy (first path) wins over a personal one
                continue
            seen.add(name)
            plugin = Plugin(
                name=name,
                path=folder,
                description=str(meta.get("description", "")),
                version=str(meta.get("version", "")),
                enabled=bool(meta.get("enabled", True)),
                claude_plugin=(folder / ".claude-plugin" / "plugin.json").exists(),
            )
            cfg_file = folder / "config.toml"
            if cfg_file.exists():
                try:
                    plugin.config = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
                except tomllib.TOMLDecodeError as e:
                    plugin.error = f"config.toml: {e}"
                    plugin.enabled = False
            found.append(plugin)
    return found


def load_hooks(plugin: Plugin) -> None:
    hooks_file = plugin.path / "hooks.py"
    if not plugin.enabled or not hooks_file.exists():
        return
    mod_name = f"reviewer_bot_plugin_{plugin.name.replace('-', '_')}"
    try:
        spec = importlib.util.spec_from_file_location(mod_name, hooks_file)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
        plugin.module = module
    except Exception as e:  # a broken plugin must not stop the bot
        plugin.error = f"hooks.py: {type(e).__name__}: {e}"
        log.exception("plugin %s failed to load", plugin.name)


def merge_config(base: dict, fragment: dict) -> dict:
    """Merge a plugin's config fragment: tables merge, [[skills]] append."""
    out = dict(base)
    for k, v in fragment.items():
        if k == "skills" and isinstance(v, list):
            out["skills"] = list(out.get("skills", [])) + v
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge_config(out[k], v)
        else:
            out[k] = v
    return out


class Hooks:
    """Calls plugin hooks in order, isolating failures."""

    def __init__(self, plugins: list[Plugin] | None = None):
        self.plugins = [p for p in plugins or [] if p.enabled and p.module is not None]

    def _each(self, name: str):
        for p in self.plugins:
            fn = getattr(p.module, name, None)
            if callable(fn):
                yield p, fn

    def transform(self, name: str, value, *args):
        for p, fn in self._each(name):
            try:
                result = fn(value, *args)
                if result is not None:
                    value = result
            except Exception:
                log.exception("plugin %s: hook %s failed; ignoring it", p.name, name)
        return value

    def notify(self, name: str, *args) -> None:
        for p, fn in self._each(name):
            try:
                fn(*args)
            except Exception:
                log.exception("plugin %s: hook %s failed; ignoring it", p.name, name)

    def text(self, name: str, *args) -> str:
        parts = []
        for p, fn in self._each(name):
            try:
                out = fn(*args)
                if out:
                    parts.append(str(out).strip())
            except Exception:
                log.exception("plugin %s: hook %s failed; ignoring it", p.name, name)
        return "\n".join(parts)

    def actions(self) -> list[Action]:
        out: list[Action] = []
        for p, fn in self._each("actions"):
            try:
                for a in fn() or []:
                    a.plugin = p.name
                    out.append(a)
            except Exception:
                log.exception("plugin %s: actions() failed", p.name)
        return out


@dataclass
class Context:
    """What hooks get to read. Everything is plain data except `cfg`."""

    cfg: Any
    repo: str = ""
    number: int = 0
    url: str = ""
    title: str = ""
    author: str = ""
    changed_files: list[str] = field(default_factory=list)
    dry_run: bool = False
