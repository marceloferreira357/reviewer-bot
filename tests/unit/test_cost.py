"""Cost controls: size-gated agents, cheaper models for specialists, lean sessions."""

import os
import re
import unittest
from pathlib import Path

from reviewer_bot import config
from reviewer_bot.bot import select_skills
from reviewer_bot.claude_runner import build_command, model_costs, session_env
from reviewer_bot.config import ClaudeConfig, SkillConfig

ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = ROOT / "plugins" / "review-agents" / "skills"


class MinChangedLinesTest(unittest.TestCase):
    SKILLS = [
        SkillConfig("code-review", required=True, min_changed_lines=500),
        SkillConfig("perf", min_changed_lines=150),
        SkillConfig("always"),
    ]

    def names(self, lines):
        return [s.name for s in select_skills(self.SKILLS, "o/app", ["a.ts"], False, changed_lines=lines)]

    def test_small_pr_skips_size_gated_specialists(self):
        self.assertEqual(self.names(40), ["code-review", "always"])

    def test_big_pr_runs_them(self):
        self.assertEqual(self.names(150), ["code-review", "perf", "always"])

    def test_unknown_size_never_gates(self):
        self.assertEqual(self.names(None), ["code-review", "perf", "always"])


class TierTest(unittest.TestCase):
    """Small PRs get one combined specialist agent; bigger ones get the full set."""

    def names(self, lines, files=("src/orders/service.ts",), re_review=False):
        cfg = config.load(use_local=False)
        chosen = select_skills(cfg.skills, "a/b", list(files), re_review, changed_lines=lines)
        return {s.name.split(":")[-1] for s in chosen}

    SEPARATE = {"engineering", "regression-check", "test-gaps", "performance", "docs-drift"}

    def test_small_and_medium_prs_get_one_specialist_agent(self):
        got = self.names(2500)
        self.assertIn("specialists", got)
        self.assertIn("code-review", got)
        self.assertFalse(self.SEPARATE & got)

    def test_big_pr_gets_the_separate_specialists(self):
        got = self.names(3000)
        self.assertNotIn("specialists", got)
        self.assertLessEqual(self.SEPARATE, got)

    def test_tiers_meet_without_a_gap(self):
        for lines in (1, 2999, 3000, 9000):
            got = self.names(lines)
            self.assertTrue("specialists" in got or got >= self.SEPARATE, lines)

    def test_docs_only_pr_runs_neither(self):
        self.assertFalse(({"specialists"} | self.SEPARATE) & self.names(30, files=["README.md"]))

    def test_max_changed_lines_never_drops_a_required_skill(self):
        skills = [SkillConfig("code-review", required=True, max_changed_lines=10)]
        self.assertEqual(len(select_skills(skills, "o/a", ["a.ts"], False, changed_lines=999)), 1)


class SessionTest(unittest.TestCase):
    def test_user_settings_left_out_by_default(self):
        cmd = build_command(ClaudeConfig(), "p")
        self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "project,local")
        self.assertLess(cmd.index("--setting-sources"), cmd.index("--disallowedTools"))

    def test_setting_sources_can_be_cleared(self):
        self.assertNotIn("--setting-sources", build_command(ClaudeConfig(setting_sources=""), "p"))

    def test_auto_memory_disabled_unless_asked(self):
        self.assertEqual(session_env(ClaudeConfig())["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        env = session_env(ClaudeConfig(disable_auto_memory=False))
        self.assertEqual(env.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY"), os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY"))

    def test_model_costs_from_result(self):
        final = {"modelUsage": {"claude-opus-5-5": {"costUSD": 1.23456}, "claude-sonnet-5-5": {"costUSD": 0.5}}}
        self.assertEqual(model_costs(final), {"claude-opus-5-5": 1.2346, "claude-sonnet-5-5": 0.5})
        self.assertEqual(model_costs({}), {})


class SpecialistModelsTest(unittest.TestCase):
    def test_every_shipped_specialist_runs_on_sonnet(self):
        # The orchestrator and code-review stay on the session model and verify
        # the specialists' important findings, so these can run cheaper.
        for skill in sorted(SKILLS_DIR.glob("*/SKILL.md")):
            front = skill.read_text(encoding="utf-8").split("---")[1]
            with self.subTest(skill=skill.parent.name):
                self.assertRegex(front, re.compile(r"^model: sonnet$", re.M))
                self.assertRegex(front, re.compile(r"^context: fork$", re.M))


if __name__ == "__main__":
    unittest.main()


def test_lean_agent_sessions_skip_project_settings_and_most_tools():
    from reviewer_bot.claude_runner import build_command
    from reviewer_bot.config import ClaudeConfig

    cfg = ClaudeConfig()
    lean = build_command(cfg, "p", schema=None, lean=True)
    assert lean[lean.index("--setting-sources") + 1] == ""
    assert lean[lean.index("--tools") + 1] == "Read,Grep,Glob,Bash"
    full = build_command(cfg, "p", schema=None)
    assert full[full.index("--setting-sources") + 1] == "project,local" and "--tools" not in full
    off = build_command(ClaudeConfig(lean_agents=False), "p", schema=None, lean=True)
    assert off[off.index("--setting-sources") + 1] == "project,local"
    assert lean[-len(full[full.index("--disallowedTools") :]) :] == full[full.index("--disallowedTools") :]
