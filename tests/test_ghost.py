"""Tests for git-ghost core logic."""

import os
import subprocess
from pathlib import Path

import pytest

from git_ghost import GhostIndex
from git_ghost.errors import CommitError, GhostError, PushError, RepoNotFoundError

from .conftest import git


class TestGhostIndex:
    def test_add_and_status(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"hello world", "hello.txt")
            entries = ghost.status()
            assert ("A", "hello.txt") in entries

    def test_add_from_disk(self, repo: Path):
        (repo / "newfile.py").write_text("print('hi')\n")
        with GhostIndex(repo) as ghost:
            blob = ghost.add_file_from_disk(repo / "newfile.py")
            assert len(blob) == 40
            entries = ghost.status()
            assert ("A", "newfile.py") in entries

    def test_remove(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.remove_file("README.md")
            entries = ghost.status()
            assert ("D", "README.md") in entries

    def test_diff(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"new content", "new.txt")
            d = ghost.diff()
            assert "new.txt" in d
            assert "new content" in d

    def test_commit(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"generated artifact", "build/output.bin")
            sha = ghost.commit("Add build artifact")
            assert len(sha) == 40
            # Verify commit exists
            result = subprocess.run(
                ["git", "cat-file", "-t", sha],
                cwd=repo, capture_output=True, text=True,
            )
            assert result.stdout.strip() == "commit"

    def test_commit_message_preserved(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"data", "data.txt")
            sha = ghost.commit("My special message")
            result = subprocess.run(
                ["git", "log", "-1", "--format=%s", sha],
                cwd=repo, capture_output=True, text=True,
            )
            assert result.stdout.strip() == "My special message"

    def test_commit_parent_chain(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"v1", "file.txt")
            sha1 = ghost.commit("first")
            # Second commit should have first as parent
            ghost.add_file(b"v2", "file.txt")
            sha2 = ghost.commit("second")
            result = subprocess.run(
                ["git", "log", "--oneline", sha2],
                cwd=repo, capture_output=True, text=True,
            )
            assert "second" in result.stdout
            assert "first" in result.stdout
            assert "initial" in result.stdout

    def test_working_tree_untouched(self, repo: Path):
        """The core guarantee: working tree is never modified."""
        before = {p.name for p in repo.iterdir()}
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"should not appear", "ghost_file.txt")
            sha = ghost.commit("ghost commit")
        after = {p.name for p in repo.iterdir()}
        assert before == after
        assert "ghost_file.txt" not in after

    def test_git_status_untouched(self, repo: Path):
        """git status should show clean working tree after ghost operations."""
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"content", "temp.txt")
            ghost.commit("temp")
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo, capture_output=True, text=True,
        )
        assert result.stdout.strip() == ""

    def test_executable_mode(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"#!/bin/sh\necho hi", "script.sh", mode="100755")
            sha = ghost.commit("add script")
            result = subprocess.run(
                ["git", "ls-tree", sha, "script.sh"],
                cwd=repo, capture_output=True, text=True,
            )
            assert "100755" in result.stdout

    def test_reset(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"x", "x.txt")
            assert len(ghost.status()) > 0
            ghost.reset()
            assert ghost.status() == []

    def test_not_a_repo(self, tmp_path: Path):
        with pytest.raises(RepoNotFoundError):
            GhostIndex(tmp_path)

    def test_empty_commit_raises(self, repo: Path):
        with GhostIndex(repo) as ghost:
            with pytest.raises(CommitError, match="Nothing staged"):
                ghost.commit("empty")

    def test_multiple_files(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"1", "a.txt")
            ghost.add_file(b"2", "b.txt")
            ghost.add_file(b"3", "sub/c.txt")
            entries = ghost.status()
            paths = {p for _, p in entries}
            assert paths == {"a.txt", "b.txt", "sub/c.txt"}


def commit_file(repo: Path, name: str, content: bytes = b"x\n") -> None:
    (repo / name).write_bytes(content)
    git(repo, "add", name)
    git(repo, "commit", "-qm", f"add {name}")


def ghost_commit(repo: Path, path: str, content: bytes = b"ghost\n") -> str:
    with GhostIndex(repo) as ghost:
        ghost.add_file(content, path)
        return ghost.commit("ghost")


class TestStaging:
    def test_main_index_and_files_are_byte_identical(self, repo: Path):
        before = {p: p.read_bytes() for p in (repo / ".git/index", repo / "README.md")}
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"changed", "README.md")
            ghost.status()
            ghost.diff()
            ghost.commit("change")
        assert {p: p.read_bytes() for p in before} == before

    def test_status_ignores_what_is_on_disk(self, repo: Path):
        (repo / "README.md").write_bytes(b"local edit\n")
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"x", "x.txt")
            assert ghost.status() == [("A", "x.txt")]

    def test_non_ascii_path(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"x", "caf\u00e9/\u65e5\u672c.txt")
            assert ghost.status() == [("A", "caf\u00e9/\u65e5\u672c.txt")]

    def test_diff_keeps_line_endings_and_odd_bytes(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"one\r\n\xff\n", "x.txt")
            diff = ghost.diff().encode("utf-8", "surrogateescape")
        assert b"+one\r\n+\xff\n" in diff

    def test_add_nested_file_from_disk(self, repo: Path):
        (repo / "sub").mkdir()
        (repo / "sub/f.txt").write_bytes(b"f\n")
        with GhostIndex(repo) as ghost:
            ghost.add_file_from_disk(repo / "sub/f.txt")
            assert ghost.status() == [("A", "sub/f.txt")]

    def test_path_is_from_repo_root_when_opened_in_a_subfolder(self, repo: Path):
        (repo / "docs").mkdir()
        (repo / "docs/guide.md").write_bytes(b"g\n")
        with GhostIndex(repo / "docs") as ghost:
            ghost.add_file_from_disk(repo / "docs/guide.md")
            assert ghost.status() == [("A", "docs/guide.md")]

    def test_add_ignored_file_from_disk(self, repo: Path):
        commit_file(repo, ".gitignore", b"dist/\n")
        (repo / "dist").mkdir()
        (repo / "dist/out").write_bytes(b"o")
        with GhostIndex(repo) as ghost:
            ghost.add_file_from_disk(repo / "dist/out")
            assert ghost.status() == [("A", "dist/out")]

    @pytest.mark.parametrize("relpath", [None, "copy.txt"])
    def test_add_from_disk_converts_line_endings_like_git_add(self, repo: Path, relpath):
        git(repo, "config", "core.autocrlf", "true")
        (repo / "w.txt").write_bytes(b"a\r\nb\r\n")
        with GhostIndex(repo) as ghost:
            blob = ghost.add_file_from_disk(repo / "w.txt", relpath)
        assert git(repo, "cat-file", "blob", blob) == "a\nb\n"

    def test_add_file_stores_exact_bytes(self, repo: Path):
        git(repo, "config", "core.autocrlf", "true")
        with GhostIndex(repo) as ghost:
            blob = ghost.add_file(b"a\r\n", "w.txt")
        assert git(repo, "cat-file", "blob", blob) == "a\r\n"

    def test_existing_executable_stays_executable(self, repo: Path):
        (repo / "run.sh").write_bytes(b"1\n")
        git(repo, "add", "run.sh")
        git(repo, "update-index", "--chmod=+x", "run.sh")
        git(repo, "commit", "-qm", "script")
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"2\n", "run.sh")
            sha = ghost.commit("update")
        assert git(repo, "ls-tree", sha, "run.sh").startswith("100755")

    @pytest.mark.skipif(os.name == "nt", reason="Windows has no executable bit")
    @pytest.mark.parametrize("relpath", [None, "bin/tool"])
    def test_executable_bit_is_read_from_disk(self, repo: Path, relpath):
        (repo / "tool").write_bytes(b"x")
        (repo / "tool").chmod(0o755)
        with GhostIndex(repo) as ghost:
            ghost.add_file_from_disk(repo / "tool", relpath)
            sha = ghost.commit("tool")
        assert git(repo, "ls-tree", sha, relpath or "tool").startswith("100755")

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need extra rights on Windows")
    def test_symlink_is_stored_as_a_link(self, repo: Path):
        (repo / "link").symlink_to("README.md")
        with GhostIndex(repo) as ghost:
            ghost.add_file_from_disk(repo / "link")
            sha = ghost.commit("link")
        assert git(repo, "ls-tree", sha, "link").startswith("120000")

    def test_remove_missing_path_is_an_error(self, repo: Path):
        with GhostIndex(repo) as ghost:
            with pytest.raises(GhostError, match="nope.txt"):
                ghost.remove_file("nope.txt")

    def test_failed_base_is_never_treated_as_empty(self, repo: Path):
        """Otherwise the commit would delete every other file."""
        tree = git(repo, "rev-parse", "HEAD^{tree}").strip()
        obj = repo / ".git/objects" / tree[:2] / tree[2:]
        obj.chmod(0o644)
        obj.unlink()
        with pytest.raises(GhostError):
            with GhostIndex(repo) as ghost:
                ghost.add_file(b"x", "x.txt")
                ghost.commit("x")


class TestCommit:
    def test_deletion_only(self, repo: Path):
        commit_file(repo, "old.txt")
        with GhostIndex(repo) as ghost:
            ghost.remove_file("old.txt")
            sha = ghost.commit("remove")
        assert git(repo, "ls-tree", "--name-only", sha).split() == ["README.md"]

    def test_unchanged_content_is_nothing_to_commit(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"# Test\n", "README.md")
            with pytest.raises(CommitError, match="Nothing staged"):
                ghost.commit("same")

    def test_does_not_revert_a_commit_made_meanwhile(self, repo: Path):
        start = git(repo, "rev-parse", "HEAD").strip()
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"r", "report.txt")
            commit_file(repo, "colleague.txt")
            sha = ghost.commit("report")
        assert git(repo, "rev-parse", f"{sha}^").strip() == start

    def test_author(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"x", "x.txt")
            sha = ghost.commit("x", author="Ann Bot <ann@bot.example>")
        who = git(repo, "log", "-1", "--format=%an|%ae|%cn", sha).strip()
        assert who == "Ann Bot|ann@bot.example|Test"

    def test_author_also_commits_when_git_has_no_identity(self, repo: Path):
        git(repo, "config", "--unset", "user.name")
        git(repo, "config", "--unset", "user.email")
        git(repo, "config", "user.useConfigOnly", "true")
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"x", "x.txt")
            sha = ghost.commit("x", author="Bot <b@b.example>")
        assert git(repo, "log", "-1", "--format=%cn", sha).strip() == "Bot"

    def test_malformed_author(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"x", "x.txt")
            with pytest.raises(CommitError, match="Name <email>"):
                ghost.commit("x", author="just a name")

    def test_message_is_utf8_with_unix_newlines(self, repo: Path):
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"x", "x.txt")
            sha = ghost.commit("caf\u00e9 \u65e5\u672c\n\nbody")
        assert git(repo, "cat-file", "commit", sha).endswith("\n\ncaf\u00e9 \u65e5\u672c\n\nbody\n")

    @pytest.mark.parametrize("extra", [[], ["--object-format=sha256"]])
    def test_first_commit_in_an_empty_repo(self, tmp_path: Path, extra):
        git(tmp_path, "init", "-q", *extra)
        with GhostIndex(tmp_path) as ghost:
            ghost.add_file(b"x", "x.txt")
            sha = ghost.commit("root", author="A <a@a.example>")
        assert git(tmp_path, "ls-tree", "--name-only", sha).split() == ["x.txt"]

    def test_bare_repo(self, origin: Path):
        with GhostIndex(origin) as ghost:
            ghost.add_file(b"x", "x.txt")
            assert ghost.status() == [("A", "x.txt")]
            ghost.commit("bare", author="A <a@a.example>")

    def test_base_builds_on_another_branch(self, repo: Path):
        git(repo, "branch", "other")
        commit_file(repo, "main-only.txt")
        with GhostIndex(repo, base="other") as ghost:
            ghost.add_file(b"x", "x.txt")
            sha = ghost.commit("on other")
        assert git(repo, "ls-tree", "--name-only", sha).split() == ["README.md", "x.txt"]
        assert git(repo, "rev-parse", f"{sha}^") == git(repo, "rev-parse", "other")

    def test_unknown_base(self, repo: Path):
        with pytest.raises(GhostError, match="no-such-branch"):
            GhostIndex(repo, base="no-such-branch")


class TestPush:
    def test_default_is_the_current_branch(self, repo: Path, origin: Path):
        sha = ghost_commit(repo, "x.txt")
        GhostIndex(repo).push(sha)
        assert git(origin, "rev-parse", "main").strip() == sha

    def test_new_branch(self, repo: Path, origin: Path):
        sha = ghost_commit(repo, "x.txt")
        GhostIndex(repo).push(sha, "reports")
        assert git(origin, "rev-parse", "refs/heads/reports").strip() == sha

    def test_empty_sha_never_deletes_the_branch(self, repo: Path, origin: Path):
        """`git push origin :branch` means delete, so an empty SHA must stop here."""
        git(repo, "push", "-q", "origin", "main:reports")
        with pytest.raises(PushError):
            GhostIndex(repo).push("", "reports")
        assert "reports" in git(origin, "branch")

    def test_detached_head_needs_a_branch(self, repo: Path, origin: Path):
        sha = ghost_commit(repo, "x.txt")
        git(repo, "checkout", "-q", "--detach")
        with pytest.raises(PushError, match="branch"):
            GhostIndex(repo).push(sha)


class TestApply:
    def test_adds_and_deletes_files(self, repo: Path):
        commit_file(repo, "old.txt")
        with GhostIndex(repo) as ghost:
            ghost.add_file(b"new\n", "new.txt")
            ghost.remove_file("old.txt")
            sha = ghost.commit("swap")
            ghost.apply(sha)
        assert (repo / "new.txt").read_bytes() == b"new\n"
        assert not (repo / "old.txt").exists()

    def test_keeps_unsaved_work_in_other_files(self, repo: Path):
        sha = ghost_commit(repo, "new.txt")
        (repo / "README.md").write_bytes(b"my unsaved work\n")
        GhostIndex(repo).apply(sha)
        assert (repo / "README.md").read_bytes() == b"my unsaved work\n"
        assert (repo / "new.txt").exists()

    def test_keeps_commits_made_since(self, repo: Path):
        sha = ghost_commit(repo, "new.txt")
        commit_file(repo, "later.txt")
        GhostIndex(repo).apply(sha)
        assert (repo / "later.txt").exists() and (repo / "new.txt").exists()

    def test_refuses_to_overwrite_an_edited_file(self, repo: Path):
        sha = ghost_commit(repo, "README.md")
        (repo / "README.md").write_bytes(b"mine\n")
        with pytest.raises(GhostError, match="README.md"):
            GhostIndex(repo).apply(sha)
        assert (repo / "README.md").read_bytes() == b"mine\n"

    @pytest.mark.parametrize("name", ["loose.txt", "out/x.txt"])
    def test_refuses_to_overwrite_untracked_and_ignored_files(self, repo: Path, name):
        commit_file(repo, ".gitignore", b"out/\n")
        sha = ghost_commit(repo, name)
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_bytes(b"mine\n")
        with pytest.raises(GhostError, match=name):
            GhostIndex(repo).apply(sha)
        assert (repo / name).read_bytes() == b"mine\n"

    def test_refuses_to_replace_an_ignored_file_with_a_folder(self, repo: Path):
        commit_file(repo, ".gitignore", b"out\n")
        sha = ghost_commit(repo, "out/x.txt")
        (repo / "out").write_bytes(b"mine\n")
        with pytest.raises(GhostError, match="out"):
            GhostIndex(repo).apply(sha)
        assert (repo / "out").read_bytes() == b"mine\n"


def test_missing_folder(tmp_path: Path):
    with pytest.raises(RepoNotFoundError):
        GhostIndex(tmp_path / "nope")
