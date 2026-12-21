# Author: Kaike Costa
# Records Git checkpoints and test evidence for coding-agent handoffs.

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3
import stat
import subprocess
import sys
from datetime import datetime, timezone
from uuid import uuid4


class CheckpointError(Exception):
    pass


def git(directory, *args):
    result = subprocess.run(
        ["git", "--no-optional-locks", *args],
        cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if result.returncode:
        detail = os.fsdecode(result.stderr).strip()
        raise CheckpointError(detail or f"Git command failed: {args[0]}")
    return result.stdout


def changed_files(directory):
    status = git(
        directory, "status", "--porcelain=v1", "-z", "--no-renames",
        "--untracked-files=all", "--ignore-submodules=none",
    )
    return {os.fsdecode(item[3:]): item[:2].decode("ascii")
            for item in status.split(b"\0") if item}


def working_file_digest(path, index_entries):
    if any(entry.startswith("160000 ") for entry in index_entries):
        raise CheckpointError(f"Cannot fingerprint a dirty submodule: {path.name!r}")
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return "deleted"
    if stat.S_ISLNK(mode):
        return "symlink:" + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
    if stat.S_ISDIR(mode):
        return "directory"
    if not stat.S_ISREG(mode):
        raise CheckpointError(f"Cannot fingerprint a special file: {path.name!r}")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return f"{stat.S_IMODE(mode):o}:{digest}"


def snapshot(root):
    head = git(root, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
    status = changed_files(root)
    index = {}
    if status:
        for item in git(root, "ls-files", "--stage", "-z").split(b"\0"):
            if item:
                stage, raw_path = item.split(b"\t", 1)
                path = os.fsdecode(raw_path)
                if path in status:
                    index.setdefault(path, []).append(stage.decode("ascii"))

    files = {
        path: [code, index.get(path, []), working_file_digest(root / path, index.get(path, []))]
        for path, code in sorted(status.items())
    }
    if status != changed_files(root) or head != git(
        root, "rev-parse", "--verify", "HEAD"
    ).decode("ascii").strip():
        raise CheckpointError("Git changed while the snapshot was being read. Try again.")
    return {"head": head, "files": files}


def read_task(database):
    row = database.execute("SELECT data FROM checkpoint WHERE slot = 1").fetchone()
    if row is None:
        raise CheckpointError("No checkpoint exists. Run start first.")
    return json.loads(row[0])


def save_task(database, task):
    database.execute(
        "INSERT OR REPLACE INTO checkpoint (slot, data) VALUES (1, ?)", (json.dumps(task),)
    )


def scope_path(value):
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or PureWindowsPath(value).drive or ".." in path.parts:
        raise argparse.ArgumentTypeError("Scope paths must be relative to the Git root.")
    return path.as_posix()


def start(database, root, args):
    baseline = snapshot(root)
    with database:
        database.execute("BEGIN IMMEDIATE")
        if not args.replace and database.execute(
            "SELECT 1 FROM checkpoint WHERE slot = 1"
        ).fetchone():
            raise CheckpointError("A checkpoint already exists. Use --replace to start over.")
        save_task(database, {
            "id": uuid4().hex,
            "goal": args.goal,
            "scope": args.allow,
            "baseline": baseline,
            "tests": [],
        })
    print(f"Checkpoint recorded at {baseline['head'][:10]}.")
    print(f"Pre-existing changed paths: {len(baseline['files'])}")
    return 0


def record_test(database, root, args):
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise CheckpointError("Provide a command after the test label.")
    task = read_task(database)
    before = snapshot(root)
    result = subprocess.run(command, cwd=root)
    after = snapshot(root)
    test = {
        "label": args.label,
        "exit_code": result.returncode,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "snapshot": after if before == after else None,
    }
    with database:
        database.execute("BEGIN IMMEDIATE")
        current_task = read_task(database)
        if current_task["id"] != task["id"]:
            raise CheckpointError("The checkpoint was replaced during the test. Run it again.")
        current_task["tests"] = [
            entry for entry in current_task["tests"] if entry["label"] != args.label
        ] + [test]
        save_task(database, current_task)
    if before != after:
        print("Recorded the exit code, but the Git snapshot changed during the test.", file=sys.stderr)
    return result.returncode


def report(database, root, args):
    task = read_task(database)
    baseline = task["baseline"]
    current = snapshot(root)
    committed = set()
    if current["head"] != baseline["head"]:
        committed = {
            os.fsdecode(path) for path in git(
                root, "diff", "--name-only", "--no-renames", "-z",
                baseline["head"], current["head"], "--"
            ).split(b"\0") if path
        }
    initial_files = baseline["files"]
    current_files = current["files"]
    paths = committed | initial_files.keys() | current_files.keys()
    changed = sorted(
        path for path in paths
        if path in committed or initial_files.get(path) != current_files.get(path)
    )
    outside_scope = [
        path for path in changed if task["scope"] and not any(
            allowed == "." or path == allowed or path.startswith(allowed + "/")
            for allowed in task["scope"]
        )
    ]
    tests = [
        {
            "label": entry["label"],
            "exit_code": entry["exit_code"],
            "finished_at": entry["finished_at"],
            "evidence": (
                "workspace_changed_during_test" if entry["snapshot"] is None else
                "current" if entry["snapshot"] == current else "stale"
            ),
        }
        for entry in task["tests"]
    ]
    passing_tests = {
        test["label"] for test in tests
        if test["evidence"] == "current" and test["exit_code"] == 0
    }
    unmet_tests = sorted(set(args.require_test) - passing_tests)
    print(json.dumps({
        "goal": task["goal"],
        "baseline_commit": baseline["head"],
        "current_commit": current["head"],
        "allowed_paths": task["scope"],
        "changed_since_start": changed,
        "pre_existing_changes_untouched": sorted(initial_files.keys() - set(changed)),
        "outside_scope": outside_scope,
        "tests": tests,
        "unmet_test_requirements": unmet_tests,
    }, indent=2))
    return 1 if outside_scope or unmet_tests else 0


def main():
    parser = argparse.ArgumentParser(description="Local Git handoffs for coding agents.")
    actions = parser.add_subparsers(dest="action", required=True)
    begin = actions.add_parser("start", help="Capture the worktree before making changes.")
    begin.add_argument("goal")
    begin.add_argument("--allow", type=scope_path, action="append", default=[], metavar="PATH")
    begin.add_argument("--replace", action="store_true", help="Replace the active local checkpoint.")
    test = actions.add_parser("test", help="Run an explicit command and record its exit code.")
    test.add_argument("label")
    test.add_argument("command", nargs=argparse.REMAINDER)
    handoff = actions.add_parser("report", help="Write a JSON handoff and check scope and tests.")
    handoff.add_argument("--require-test", action="append", default=[], metavar="LABEL")
    args = parser.parse_args()

    try:
        root = Path(os.fsdecode(git(None, "rev-parse", "--show-toplevel")).rstrip("\r\n"))
        git_directory = Path(os.fsdecode(git(root, "rev-parse", "--absolute-git-dir")).rstrip("\r\n"))
        database_path = git_directory / "agent-checkpoint.sqlite3"
        if args.action != "start" and not database_path.is_file():
            raise CheckpointError("No checkpoint exists. Run start first.")
        database = sqlite3.connect(database_path)
        try:
            with database:
                database.execute(
                    "CREATE TABLE IF NOT EXISTS checkpoint (slot INTEGER PRIMARY KEY, data TEXT NOT NULL)"
                )
            if args.action == "start":
                return start(database, root, args)
            if args.action == "test":
                return record_test(database, root, args)
            return report(database, root, args)
        finally:
            database.close()
    except (CheckpointError, OSError, sqlite3.Error) as error:
        print(f"Agent Checkpoint: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
