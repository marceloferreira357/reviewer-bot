import unittest

from reviewer_bot.diffutil import commentable_lines, content_hash

DIFF = """\
diff --git a/src/a.ts b/src/a.ts
index 111..222 100644
--- a/src/a.ts
+++ b/src/a.ts
@@ -10,4 +10,5 @@ export function x() {
 context10
-removed
+added11
+++weird added line12
 context13
diff --git a/src/new.ts b/src/new.ts
new file mode 100644
--- /dev/null
+++ b/src/new.ts
@@ -0,0 +1,2 @@
+one
+two
diff --git a/src/gone.ts b/src/gone.ts
deleted file mode 100644
--- a/src/gone.ts
+++ /dev/null
@@ -1,1 +0,0 @@
-bye
"""


class CommentableLinesTest(unittest.TestCase):
    def test_added_and_context_lines_on_the_right_side(self):
        lines = commentable_lines(DIFF)
        self.assertEqual(lines["src/a.ts"], {10, 11, 12, 13})
        self.assertEqual(lines["src/new.ts"], {1, 2})
        self.assertNotIn("src/gone.ts", lines)

    def test_plus_plus_plus_inside_a_hunk_is_content_not_a_header(self):
        self.assertIn(12, commentable_lines(DIFF)["src/a.ts"])


class ContentHashTest(unittest.TestCase):
    def test_rebase_moves_hunks_and_blob_ids_without_changing_the_hash(self):
        rebased = DIFF.replace("@@ -10,4 +10,5 @@", "@@ -40,4 +42,5 @@").replace("index 111..222", "index 999..888")
        self.assertEqual(content_hash(DIFF), content_hash(rebased))

    def test_a_code_change_changes_the_hash(self):
        self.assertNotEqual(content_hash(DIFF), content_hash(DIFF.replace("+added11", "+fixed11")))


if __name__ == "__main__":
    unittest.main()


def test_file_hashes_and_delta_pick_out_only_the_files_the_author_touched():
    from reviewer_bot.diffutil import delta_files, file_hashes

    before = file_hashes(DIFF)
    edited = DIFF.replace("+one", "+uno").replace("@@ -10,4 +10,5 @@", "@@ -11,4 +11,5 @@")
    assert delta_files(before, file_hashes(edited)) == ["src/new.ts"]  # a.ts only moved
    assert delta_files(before, before) == []
