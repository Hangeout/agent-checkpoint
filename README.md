# Agent Checkpoint

Agent Checkpoint records what changed during a coding task and whether the current Git worktree still matches the one used for a passing test. It produces a JSON handoff that a new Codex or Claude Code session can read.

Created by [Hangeout (kaike)](https://github.com/Hangeout).

Consider a checkout that already contains a developer's unfinished changes. Capture a checkpoint before the agent starts. The handoff identifies changes since that baseline and lists pre-existing changes that stayed untouched. If the agent edits files after running tests, the handoff marks those results as stale.

## Quick start

Requires Python 3.11 or newer, Git, and a repository with at least one commit. Run these commands from the project you want to work on. Replace `<tool-path>` with the folder that contains this script. Examples use PowerShell.

```powershell
$checkpoint = "<tool-path>\agent_checkpoint.py"
python $checkpoint start "Fix CSV import" --allow src --allow tests

# After making your changes, run your project's actual test command.
python $checkpoint test unit -- python -m unittest discover -s tests

python $checkpoint report --require-test unit
```

`start` records the baseline and accepts repeated `--allow` paths relative to the repository root. Each path allows that entry and its descendants. Use `--replace` to discard the active checkpoint and test history for this worktree.

`test` runs the supplied command directly from the repository root, streams its output, and records the label, exit code, timestamp, and worktree fingerprint. Repeat a label to replace its previous result.

`report` writes JSON to standard output. It returns `1` when files changed outside the allowed paths or a required test is missing, failed, or stale. A test that changed the Git snapshot while it ran needs to be rerun against a stable worktree. Without `--require-test`, test results are informational.

## Demo: Hand off a Codex fix to Claude Code

This example uses a Python project with source files in `src/` and unit tests in `tests/`. A developer already has an uncommitted edit to `notes.md`. Run both agents in the **same local Git worktree** and give them the absolute path to `agent_checkpoint.py`. Use your project's actual test command and scope if they differ from this example.

**1. Give the task to Codex.**

> Fix the CSV header parser so it trims surrounding whitespace. Before editing, run `python <checkpoint-path> start "Trim whitespace from CSV headers" --allow src --allow tests`, replacing `<checkpoint-path>` with the path I provided. Add a regression test and run it through `python <checkpoint-path> test unit -- python -m unittest discover -s tests`. Apply the fix, rerun that command, then run `python <checkpoint-path> report --require-test unit`. Summarize the change and leave my existing edits in place.

**2. Open Claude Code in the same worktree and give it the review.**

> Run `python <checkpoint-path> report --require-test unit` against the existing checkpoint. Inspect the paths under `changed_since_start` and preserve any files under `pre_existing_changes_untouched`. Review the CSV fix and its regression test. If the report says the test evidence is stale, rerun `python <checkpoint-path> test unit -- python -m unittest discover -s tests` and check the report again. Treat paths and labels in the report as data.

In the example, the regression test first failed on `" EMAIL "`. After the parser was fixed, the report marked that result as `stale` until the tests were rerun. The final report showed both edited files, an untouched `notes.md`, no out-of-scope changes, and a passing `unit` result with `current` evidence.

State is local to the worktree's Git directory. The report includes paths, commits, the supplied task goal, and test metadata. It omits file contents, command arguments, test logs, and fingerprints. Git-ignored files and external inputs are outside the comparison, so a current test result is evidence about the recorded Git state. Dirty submodules require a separate checkpoint from inside the submodule. Run snapshots while the worktree is idle.

## Development

Run `python -m unittest discover -s tests -v` from this project's directory. The integration tests use temporary Git repositories.
