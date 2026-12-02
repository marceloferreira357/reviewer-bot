"""reviewcontext: the groundwork Python does so agents don't spend turns on it."""

import subprocess

from reviewer_bot import reviewcontext as rc

DIFF = """\
diff --git a/src/billing/refund.ts b/src/billing/refund.ts
--- a/src/billing/refund.ts
+++ b/src/billing/refund.ts
@@ -1,3 +1,3 @@
-export function computeRefund(amount: number) {
+export async function computeRefund(amount: number, currency: string) {
+export const REFUND_LIMIT = 5
+export default function main() {}
 const helper = 1
+  export function nested() {}
diff --git a/app/jobs.py b/app/jobs.py
+++ b/app/jobs.py
+def reconcile_ledger(day):
+    def inner():
+class LedgerRow:
"""


def test_changed_symbols_are_exported_names_in_diff_order():
    assert rc.changed_symbols(DIFF) == ["computeRefund", "REFUND_LIMIT", "nested", "reconcile_ledger", "LedgerRow"]


def test_generic_and_short_names_are_skipped():
    assert rc.changed_symbols("+export const foo = 1\n+export function index() {}\n+def main():\n") == []


def _repo(tmp_path):
    files = {
        "src/billing/refund.ts": "export async function computeRefund(a: number) { return a }\n",
        "src/orders/cancel.ts": "import { computeRefund } from '../billing/refund'\nconst x = computeRefund(1)\n",
        "src/billing/refund.spec.ts": "import { computeRefund } from './refund'\n",
        "test/orders.test.ts": "import '../src/billing/refund'\n",
        "dist/bundle.js": "computeRefund()\n",
    }
    for path, text in files.items():
        f = tmp_path / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    for cmd in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *cmd], cwd=tmp_path, check=True)
    return tmp_path


def test_build_lists_callers_outside_the_diff_and_related_specs(tmp_path):
    repo = _repo(tmp_path)
    text = rc.build(repo, DIFF, ["src/billing/refund.ts"], ignore=["**/dist/**"])
    assert "`computeRefund`: 3 use(s)" in text  # cancel.ts twice + the spec; dist/ ignored
    assert "src/orders/cancel.ts:2:" in text
    assert "dist/bundle.js" not in text
    assert "- `src/billing/refund.ts`: `src/billing/refund.spec.ts`, `test/orders.test.ts`" in text
    assert "`REFUND_LIMIT`: no uses outside the changed files" in text


def test_build_never_raises_outside_a_repo(tmp_path):
    text = rc.build(tmp_path, DIFF, ["src/billing/refund.ts"], ignore=[])
    assert text.startswith("# Review context")
    assert rc.write(tmp_path / "missing-dir" / "ctx.md", tmp_path, DIFF, [], []) is None
