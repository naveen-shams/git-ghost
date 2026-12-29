"""Tests for the command line, run as separate processes like a script would."""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from .conftest import git

ROOT = Path(__file__).resolve().parent.parent


def ghost(cwd: Path, *args: str, stdin: bytes = b"", ok: bool = True, **env: str) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "git_ghost", *args],
        cwd=cwd,
        input=stdin,
        capture_output=True,
        env={**os.environ, "PYTHONPATH": str(ROOT), **env},
    )
    out, err = result.stdout.decode(), result.stderr.decode()
    assert "Traceback" not in err, err
    assert (result.returncode == 0) == ok, out + err
    return out if ok else err


def names(repo: Path, rev: str) -> list[str]:
    return git(repo, "ls-tree", "-r", "--name-only", rev).split()


def test_readme_flow(repo: Path, origin: Path):
    (repo / "dist").mkdir()
    (repo / "dist/report.pdf").write_bytes(b"pdf")
    ghost(repo, "add", "dist/report.pdf", "--relpath", "reports/report.pdf")
    ghost(repo, "add-content", "build: 1", "BUILD_INFO")
    ghost(repo, "remove", "README.md")
    status = ghost(repo, "status")
    assert status == " A\tBUILD_INFO\n D\tREADME.md\n A\treports/report.pdf\n"
    assert "+build: 1" in ghost(repo, "diff")
    sha = ghost(repo, "commit", "-m", "report").strip()
    ghost(repo, "push", sha, "main")
    assert names(origin, "main") == ["BUILD_INFO", "reports/report.pdf"]
    assert ghost(repo, "status") == "No staged changes.\n"
    assert (repo / "README.md").exists()


def test_status_alone_does_not_pin_the_base(repo: Path):
    ghost(repo, "status")
    git(repo, "commit", "-q", "--allow-empty", "-m", "later")
    ghost(repo, "add-content", "x", "x.txt")
    sha = ghost(repo, "commit", "-m", "x").strip()
    assert git(repo, "rev-parse", f"{sha}^") == git(repo, "rev-parse", "HEAD")


def test_second_run_can_build_on_the_pushed_commit(repo: Path, origin: Path):
    for day in ("mon", "tue"):
        ghost(repo, "add-content", day, f"{day}.txt", "--base", "origin/main")
        ghost(repo, "push", ghost(repo, "commit", "-m", day).strip(), "main")
    assert names(origin, "main") == ["README.md", "mon.txt", "tue.txt"]


def test_base_cannot_change_halfway(repo: Path):
    ghost(repo, "add-content", "x", "x.txt")
    git(repo, "commit", "-q", "--allow-empty", "-m", "later")
    err = ghost(repo, "add-content", "y", "y.txt", "--base", "main", ok=False)
    assert "already staged" in err


def test_reset(repo: Path):
    ghost(repo, "add-content", "x", "x.txt")
    ghost(repo, "reset")
    assert ghost(repo, "status") == "No staged changes.\n"
    assert "Nothing staged" in ghost(repo, "commit", "-m", "x", ok=False)


def test_sessions_are_separate(repo: Path):
    ghost(repo, "add-content", "a", "a.txt", GIT_GHOST_SESSION="job-a")
    ghost(repo, "add-content", "b", "b.txt", GIT_GHOST_SESSION="job-b")
    sha = ghost(repo, "commit", "-m", "a", GIT_GHOST_SESSION="job-a").strip()
    assert names(repo, sha) == ["README.md", "a.txt"]
    assert ghost(repo, "status", GIT_GHOST_SESSION="job-b") == " A\tb.txt\n"


@pytest.mark.parametrize("name", ["../x", "a/b", ".."])
def test_session_name_cannot_be_a_path(repo: Path, name: str):
    assert "session" in ghost(repo, "status", ok=False, GIT_GHOST_SESSION=name)


def test_simultaneous_adds_never_lose_a_file_silently(repo: Path):
    def add(n: int) -> bool:
        try:
            ghost(repo, "add-content", "x", f"{n}.txt")
            return True
        except AssertionError:
            return False  # git's own lock turned it away, with an error

    with ThreadPoolExecutor(4) as pool:
        worked = list(pool.map(add, range(8)))
    staged = ghost(repo, "status")
    assert any(worked)
    assert all(f"{n}.txt" in staged for n in range(8) if worked[n])


def test_mode_applies_to_a_file_from_disk(repo: Path):
    (repo / "run.sh").write_bytes(b"x")
    ghost(repo, "add", "run.sh", "--mode", "100755")
    sha = ghost(repo, "commit", "-m", "x").strip()
    assert git(repo, "ls-tree", sha, "run.sh").startswith("100755")


def test_stdin_and_dash_c(repo: Path, tmp_path: Path):
    ghost(tmp_path, "-C", "repo", "add", "-", "--relpath", "in.bin", stdin=b"\x00\r\n\xff")
    sha = ghost(tmp_path, "-C", "repo", "commit", "-m", "x").strip()
    raw = subprocess.run(["git", "cat-file", "blob", f"{sha}:in.bin"], cwd=repo, capture_output=True)
    assert raw.stdout == b"\x00\r\n\xff"


def test_non_ascii_output(repo: Path):
    ghost(repo, "add-content", "\u65e5\u672c", "\u65e5\u672c.txt")
    assert "\u65e5\u672c.txt" in ghost(repo, "status")
    assert "+\u65e5\u672c" in ghost(repo, "diff")


def test_windows_style_path(repo: Path):
    if os.name != "nt":
        pytest.skip("a backslash is an ordinary character here")
    ghost(repo, "add-content", "x", ".\\sub\\x.txt")
    assert ghost(repo, "status") == " A\tsub/x.txt\n"


@pytest.mark.parametrize("where", ["missing.txt", "../missing.txt", "."])
def test_unreadable_file_is_a_plain_error(repo: Path, where: str):
    assert ghost(repo, "add", where, ok=False).startswith("error: ")


def test_works_in_a_linked_worktree(repo: Path, tmp_path: Path):
    git(repo, "worktree", "add", "-q", str(tmp_path / "wt"))
    ghost(tmp_path / "wt", "add-content", "x", "x.txt")
    assert ghost(tmp_path / "wt", "status") == " A\tx.txt\n"
    assert ghost(repo, "status") == "No staged changes.\n"


def test_push_from_a_shallow_clone(repo: Path, origin: Path, tmp_path: Path):
    git(repo, "commit", "-q", "--allow-empty", "-m", "two")
    git(repo, "push", "-q", "origin", "main")
    git(tmp_path, "clone", "-q", "--depth=1", origin.as_uri(), "ci")
    ghost(tmp_path / "ci", "add-content", "x", "x.txt")
    sha = ghost(tmp_path / "ci", "commit", "-m", "x", "--author", "Bot <b@b.example>").strip()
    ghost(tmp_path / "ci", "push", sha)
    assert names(origin, "main") == ["README.md", "x.txt"]


def test_failed_add_does_not_pin_an_old_base(repo: Path):
    ghost(repo, "add-content", "x", "../outside.txt", ok=False)
    git(repo, "commit", "-q", "--allow-empty", "-m", "later")
    ghost(repo, "add-content", "x", "x.txt")
    sha = ghost(repo, "commit", "-m", "x").strip()
    assert git(repo, "rev-parse", f"{sha}^") == git(repo, "rev-parse", "HEAD")


COMMANDS = ["add", "add-content", "remove", "reset", "status", "diff", "commit", "push", "apply"]


def test_no_command_shows_the_help(tmp_path: Path):
    result = subprocess.run(
        [sys.executable, "-m", "git_ghost"],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    assert result.returncode == 2    # still an error for a script
    assert result.stderr == ""
    assert result.stdout == ghost(tmp_path, "--help")
    listed = [line.split()[0] for line in result.stdout.splitlines() if line.startswith("  ")]
    assert [name for name in listed if name in COMMANDS] == COMMANDS


@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_explains_itself(tmp_path: Path, command: str):
    out = ghost(tmp_path, command, "--help")
    assert out.startswith(f"usage: git-ghost {command} ")
    assert f"example:\n  git-ghost {command}" in out


@pytest.mark.parametrize("command", [[], ["add"]])
def test_help_is_plain_text(tmp_path: Path, command: list[str]):
    assert "\x1b" not in ghost(tmp_path, *command, "--help", FORCE_COLOR="1")
