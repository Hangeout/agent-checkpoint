import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "agent_checkpoint.py"


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.git("init", "--quiet", "--template=")
        self.git("config", "core.hooksPath", str(self.root / ".git" / "no-hooks"))
        self.git("config", "user.name", "Checkpoint Test")
        self.git("config", "user.email", "checkpoint@example.invalid")
        self.git("config", "commit.gpgSign", "false")
        self.write("src/import.py", "original\n")
        self.write("notes.txt", "original notes\n")
        self.git("add", ".")
        self.git("commit", "--quiet", "-m", "Initial test fixture")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def run_checkpoint(self, *args, expected=0):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def test_handoff_preserves_preexisting_changes_and_checks_scope(self):
        self.write("notes.txt", "user work in progress\n")
        self.run_checkpoint("start", "Fix import", "--allow", "src")
        self.write("src/import.py", "fixed\n")
        self.write("src-other.py", "outside the allowed directory\n")
        report = json.loads(self.run_checkpoint("report", expected=1))
        self.assertEqual(report["changed_since_start"], ["src-other.py", "src/import.py"])
        self.assertEqual(report["outside_scope"], ["src-other.py"])
        self.assertEqual(report["pre_existing_changes_untouched"], ["notes.txt"])

    def test_test_evidence_becomes_stale_even_if_git_status_is_the_same(self):
        self.run_checkpoint("start", "Fix import")
        self.write("src/import.py", "revision 1\n")
        self.run_checkpoint("test", "unit", "--", sys.executable, "-c", "print('passed')")
        report = json.loads(self.run_checkpoint("report", "--require-test", "unit"))
        self.assertEqual(report["tests"][0]["evidence"], "current")
        self.write("src/import.py", "revision 2\n")
        report = json.loads(self.run_checkpoint("report", "--require-test", "unit", expected=1))
        self.assertEqual(report["tests"][0]["evidence"], "stale")
        self.assertEqual(report["unmet_test_requirements"], ["unit"])

    def test_commits_and_tests_that_edit_files_are_visible(self):
        self.run_checkpoint("start", "Fix import", "--allow", "src")
        self.write("src/import.py", "committed fix\n")
        self.git("add", "src/import.py")
        self.git("commit", "--quiet", "-m", "Fix import")
        self.run_checkpoint(
            "test", "unit", "--", sys.executable, "-c",
            "from pathlib import Path; Path('notes.txt').write_text('changed by test')",
        )
        report = json.loads(self.run_checkpoint("report", "--require-test", "unit", expected=1))
        self.assertEqual(report["changed_since_start"], ["notes.txt", "src/import.py"])
        self.assertEqual(report["tests"][0]["evidence"], "workspace_changed_during_test")


if __name__ == "__main__":
    unittest.main()
