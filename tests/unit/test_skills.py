import unittest

from reviewer_bot.bot import select_skills
from reviewer_bot.claude_runner import build_command, build_prompt, describe, missing_required
from reviewer_bot.config import ClaudeConfig, SkillConfig

SKILLS = [
    SkillConfig("code-review", "{effort} {url}", required=True),
    SkillConfig("security-review", paths=["**/*auth*", "**/migrations/**"], on_re_review=False),
    SkillConfig("review-agents:house-rules", repos=["shop"]),
    SkillConfig("review-agents:test-gaps", paths=["**/*.ts"], on_re_review=False),
    SkillConfig("off", enabled=False),
]


def names(skills):
    return [s.name for s in skills]


class SelectSkillsTest(unittest.TestCase):
    def test_security_only_when_sensitive_paths_change(self):
        self.assertNotIn("security-review", names(select_skills(SKILLS, "o/app", ["README.md"], False)))
        self.assertIn("security-review", names(select_skills(SKILLS, "o/app", ["src/auth/guard.ts"], False)))
        self.assertIn("security-review", names(select_skills(SKILLS, "o/app", ["db/migrations/1.sql"], False)))

    def test_root_level_file_matches_double_star_glob(self):
        self.assertIn("security-review", names(select_skills(SKILLS, "o/app", ["auth.ts"], False)))

    def test_repo_scoped_skill(self):
        self.assertIn("review-agents:house-rules", names(select_skills(SKILLS, "acme/shop", ["a.ts"], False)))
        self.assertNotIn("review-agents:house-rules", names(select_skills(SKILLS, "acme/blog", ["a.ts"], False)))

    def test_re_review_skips_first_review_only_skills_but_keeps_required(self):
        got = names(select_skills(SKILLS, "o/app", ["src/auth.ts"], True))
        self.assertEqual(got, ["code-review"])

    def test_disabled_skill_never_runs(self):
        self.assertNotIn("off", names(select_skills(SKILLS, "o/app", ["x"], False)))


class RunnerTest(unittest.TestCase):
    def test_prompt_lists_each_skill_call(self):
        p = build_prompt(
            url="U",
            title="T",
            author="A",
            base_ref="develop",
            sha="abc",
            skills=[("code-review", "high U"), ("security-review", "U")],
            repo_instructions="",
            prev_sha=None,
            previous=[],
        )
        self.assertIn('skill="code-review" args="high U"', p)
        self.assertIn('skill="security-review" args="U"', p)
        self.assertNotIn("RE-REVIEW", p)

    def test_command_loads_plugins_and_disallowed_list_comes_last(self):
        cmd = build_command(ClaudeConfig(), "P", ["/plug"])
        self.assertIn("--plugin-dir", cmd)
        self.assertIn("--strict-mcp-config", cmd)
        self.assertNotIn("--no-session-persistence", cmd)
        i = cmd.index("--disallowedTools")
        self.assertTrue(all(not a.startswith("--") for a in cmd[i + 1 :]))

    def test_missing_required_accepts_plugin_prefix_either_way(self):
        out = {"skills_run": ["house-rules", "code-review"]}
        self.assertEqual(missing_required(out, ["review-agents:house-rules", "code-review"]), [])
        self.assertEqual(missing_required({"skills_run": []}, ["code-review"]), ["code-review"])

    def test_describe_stream_events(self):
        skill = {
            "type": "assistant",
            "parent_tool_use_id": None,
            "message": {
                "content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "code-review", "args": "high U"}}]
            },
        }
        nested = {
            "type": "assistant",
            "parent_tool_use_id": "x",
            "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "/a/b.ts"}}]},
        }
        self.assertEqual(describe(skill)[0].kind, "skill")
        self.assertEqual(describe(nested)[0].kind, "sub")
        self.assertEqual(describe({"type": "user"}), [])


if __name__ == "__main__":
    unittest.main()
