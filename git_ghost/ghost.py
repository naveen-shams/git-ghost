"""Core git-ghost logic: working-tree-free commits via git plumbing.

The key insight: by using a separate GIT_INDEX_FILE, we can build up
a complete commit (blobs → tree → commit object) without ever touching
the working directory or the main index. This enables:

- CI/CD pipelines that commit build artifacts
- Cron jobs on shared checkouts
- Atomic multi-file commits from generated content
- Parallel branch operations without checkout
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Optional

from .errors import CommitError, GhostError, IndexError_, PushError, RepoNotFoundError


def _text(output: bytes) -> str:
    """Decode git output. Bytes that are not UTF-8 survive a round trip."""
    return output.decode("utf-8", "surrogateescape")


@dataclass
class GhostIndex:
    """Manages a separate git index for working-tree-free commits.

    Uses GIT_INDEX_FILE to isolate from the main index, so the working
    tree and `git status` are completely unaffected.

    Args:
        repo_path: Any folder inside the repository, or a bare repository.
        base: Commit or branch to build on (default: HEAD). It is looked up
            once, so commits that others make meanwhile are never reverted.
        session: Keep staged changes under this name inside the .git folder,
            so that a later process can continue. The default is a temporary
            index that close() deletes.
    """

    repo_path: Path
    base: Optional[str] = None
    session: Optional[str] = None
    _state: Optional[Path] = field(default=None, repr=False)  # folder with index and base
    _base_commit: Optional[str] = field(default=None, repr=False)  # None: no commits yet
    _base_tree: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        self.repo_path = Path(self.repo_path).resolve()
        git_dir = self._open_repo()
        requested = self._resolve(self.base) if self.base is not None else None

        if self.session is not None:
            if not re.fullmatch(r"\w[\w.-]*", self.session):
                raise GhostError(f"Invalid session name: {self.session!r}")
            self._state = git_dir / "git-ghost" / self.session
        wanted = requested or self._head()
        if self._started():
            self._load_base()
            if self._base_commit != wanted and not self.status():
                self.reset()  # nothing staged: a leftover, so start afresh
            elif requested:
                self._check_base(requested)
        if not self._started():
            self._set_base(wanted)

    def _open_repo(self) -> Path:
        """Move repo_path to the top of the repository and return its git dir."""
        if not self.repo_path.is_dir():
            raise RepoNotFoundError(f"No such folder: {self.repo_path}")
        result = self._run("rev-parse", "--absolute-git-dir")
        if result.returncode != 0:
            raise RepoNotFoundError(
                f"Not a git repository: {self.repo_path}\n{_text(result.stderr).strip()}"
            )
        git_dir = Path(_text(result.stdout).rstrip("\r\n"))
        top = self._run("rev-parse", "--show-toplevel")
        if top.returncode == 0:  # fails in a bare repository
            self.repo_path = Path(_text(top.stdout).rstrip("\r\n")).resolve()
        return git_dir

    # ─── Base commit ──────────────────────────────────────────────

    def _resolve(self, rev: str, error: type[GhostError] = GhostError) -> str:
        """Return the full SHA of a commit."""
        result = self._run(
            "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}"
        )
        if not rev or result.returncode != 0:
            raise error(f"Not a commit: {rev!r}")
        return _text(result.stdout).strip()

    def _head(self) -> Optional[str]:
        if self._run("rev-parse", "--verify", "--quiet", "HEAD").returncode != 0:
            return None  # new repository without commits
        return self._resolve("HEAD")

    def _empty_tree(self) -> str:
        return self._git("hash-object", "-t", "tree", "--stdin", input=b"").strip()

    def _set_base(self, commit: Optional[str]) -> None:
        self._base_commit = commit
        if commit:
            self._base_tree = self._git("rev-parse", "--verify", f"{commit}^{{tree}}").strip()
        else:
            self._base_tree = self._empty_tree()

    def _load_base(self) -> None:
        """Continue on the base that the session was started with."""
        self._set_base((self._state / "base").read_text().strip() or None)

    def _check_base(self, wanted: Optional[str]) -> None:
        if self._base_commit != wanted:
            base = (self._base_commit or "an empty repository")[:12]
            raise IndexError_(
                f"Changes are already staged on top of {base}. Commit or reset them first."
            )

    # ─── Ghost index ──────────────────────────────────────────────

    def _started(self) -> bool:
        return self._state is not None and (self._state / "index").exists()

    def _start(self) -> None:
        """Create the ghost index from the base tree, unless it exists already."""
        if self._started():
            return
        parent = self._state.parent if self._state else None
        if parent:
            parent.mkdir(exist_ok=True)
        new = Path(tempfile.mkdtemp(prefix="git-ghost-", dir=parent))
        try:
            (new / "base").write_text(self._base_commit or "")
            self._git("read-tree", self._base_tree, index=new / "index", error=IndexError_)
            if self._state:
                # A rename is atomic: of two processes that start at once, one wins.
                try:
                    os.rename(new, self._state)
                except OSError:
                    if not self._started():
                        raise
                    wanted = self._base_commit
                    self._load_base()
                    self._check_base(wanted)
            else:
                self._state, new = new, None
        finally:
            if new:
                shutil.rmtree(new, ignore_errors=True)

    def _run(
        self, *args: str, input: Optional[bytes] = None, env: Optional[dict[str, str]] = None
    ) -> subprocess.CompletedProcess:
        """Run a git command in the repo context."""
        try:
            return subprocess.run(
                ["git", *args],
                cwd=self.repo_path,
                input=input,
                env={**os.environ, **(env or {})},
                capture_output=True,
            )
        except FileNotFoundError:
            raise GhostError("git was not found. Install it and add it to your PATH.") from None

    def _git(
        self,
        *args: str,
        input: Optional[bytes] = None,
        index: Optional[Path] = None,
        env: Optional[dict[str, str]] = None,
        error: type[GhostError] = CommitError,
    ) -> str:
        """Run a git command, optionally on another index. Raise if it fails."""
        env = dict(env or {})
        if index:
            env["GIT_INDEX_FILE"] = str(index)
        result = self._run(*args, input=input, env=env)
        if result.returncode != 0:
            name = next(arg for arg in args if not arg.startswith("-"))
            raise error(f"git {name} failed: {_text(result.stderr).strip()}")
        return _text(result.stdout)

    def _ghost(self, *args: str) -> str:
        """Run a git command on the ghost index."""
        return self._git(*args, index=self._state / "index")

    def _entry(self, path: str) -> Optional[tuple[str, str]]:
        """Return (mode, blob SHA) of a path in the ghost index."""
        listing = self._ghost("--literal-pathspecs", "ls-files", "--stage", "-z", "--", path)
        for line in listing.split("\0"):
            info, _, name = line.partition("\t")
            if name == path:
                mode, sha, _ = info.split()
                return mode, sha
        return None

    def _stage(self, blob: str, path: str, mode: Optional[str]) -> None:
        if mode is None:
            entry = self._entry(path)
            mode = "100755" if entry and entry[0] == "100755" else "100644"
        self._ghost("update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}")

    # ─── Public API ───────────────────────────────────────────────

    def add_file(self, content: bytes, path: str, mode: Optional[str] = None) -> str:
        """Hash content into the object DB and stage it in the ghost index.

        Args:
            content: File content as bytes, stored exactly as given.
            path: Relative path within the repository.
            mode: File mode, such as 100755 for an executable (default: the
                mode the file already has, or 100644 for a new file).

        Returns:
            The blob SHA.
        """
        path = PurePath(path).as_posix()
        self._start()
        blob = self._git("hash-object", "-w", "--stdin", input=content).strip()
        self._stage(blob, path, mode)
        return blob

    def add_file_from_disk(
        self, filepath: Path, relpath: Optional[str] = None, mode: Optional[str] = None
    ) -> str:
        """Hash a file from disk and stage it in the ghost index.

        The file is stored the way `git add` would store it at that path,
        including line-ending conversion. The working tree is never modified.
        """
        filepath = Path(filepath)
        # Resolve folders, but not a symlink itself: git stores the link.
        filepath = (
            filepath.parent.resolve() / filepath.name if filepath.is_symlink() else filepath.resolve()
        )
        if filepath.is_dir() and not filepath.is_symlink():
            raise CommitError(f"This is a folder, not a file: {filepath}")
        self._start()

        if relpath is None and filepath.is_relative_to(self.repo_path):
            path = filepath.relative_to(self.repo_path).as_posix()
            self._ghost("update-index", "--add", "--", path)
            blob = self._entry(path)[1]
            if mode:
                self._stage(blob, path, mode)
            return blob

        path = PurePath(relpath or filepath.name).as_posix()
        blob = self._git(
            "hash-object", "-w", f"--path={path}", "--stdin", input=filepath.read_bytes()
        ).strip()
        if mode is None and os.name != "nt" and os.access(filepath, os.X_OK):
            mode = "100755"
        self._stage(blob, path, mode)
        return blob

    def remove_file(self, path: str) -> None:
        """Remove a path from the ghost index (stages a deletion)."""
        path = PurePath(path).as_posix()
        self._start()
        if self._entry(path) is None:
            raise CommitError(f"No such file in the commit: {path}")
        self._ghost("update-index", "--force-remove", "--", path)

    def status(self) -> list[tuple[str, str]]:
        """Return list of (status_code, path) for staged changes."""
        if not self._started():
            return []
        output = self._ghost(
            "diff-index", "--cached", "--no-renames", "--name-status", "-z", self._base_tree, "--"
        )
        parts = output.split("\0")
        return list(zip(parts[0::2], parts[1::2]))

    def diff(self) -> str:
        """Return the unified diff of ghost-staged changes vs base tree.

        Bytes that are not UTF-8 are kept as surrogate escapes.
        """
        if not self._started():
            return ""
        return self._ghost("diff-index", "--cached", "-p", self._base_tree, "--")

    def commit(self, message: str, author: Optional[str] = None) -> str:
        """Write tree and create a commit object. Returns the commit SHA.

        The next commit from this GhostIndex builds on this one.

        Args:
            message: Commit message.
            author: Optional "Name <email>" string.
        """
        tree = self._ghost("write-tree").strip() if self._started() else self._base_tree
        if tree == self._base_tree:
            raise CommitError("Nothing staged to commit")

        env = {}
        if author:
            match = re.fullmatch(r"\s*([^<>]*[^<>\s])\s*<([^<>]+)>\s*", author)
            if not match:
                raise CommitError(f'Author must look like "Name <email>", not {author!r}')
            env = {"GIT_AUTHOR_NAME": match[1], "GIT_AUTHOR_EMAIL": match[2]}
            if self._run("var", "GIT_COMMITTER_IDENT").returncode != 0:
                # Typical in CI: git knows no identity of its own.
                env |= {"GIT_COMMITTER_NAME": match[1], "GIT_COMMITTER_EMAIL": match[2]}

        parent = ["-p", self._base_commit] if self._base_commit else []
        text = message if message.endswith("\n") else message + "\n"
        sha = self._git(
            "-c", "i18n.commitEncoding=UTF-8", "commit-tree", tree, *parent,
            input=text.encode("utf-8", "surrogateescape"), env=env,
        ).strip()
        self._base_commit, self._base_tree = sha, tree
        return sha

    def push(self, commit_sha: str, ref: str = "HEAD") -> str:
        """Push a ghost commit to a branch on origin. Returns the push output.

        The default, HEAD, means the branch that is checked out here.
        """
        # An empty SHA would turn into ":branch", which deletes the branch.
        commit = self._resolve(commit_sha, error=PushError)
        if ref == "HEAD":
            head = self._run("symbolic-ref", "--quiet", "HEAD")
            if head.returncode != 0:
                raise PushError("No branch is checked out. Say which branch to push to.")
            ref = _text(head.stdout).strip()
        elif not ref.startswith("refs/"):
            ref = f"refs/heads/{ref}"
        result = self._run("push", "origin", f"{commit}:{ref}")
        if result.returncode != 0:
            raise PushError(f"push failed: {_text(result.stderr).strip()}")
        return _text(result.stdout + result.stderr)

    def apply(self, commit_sha: str) -> None:
        """Materialize a ghost commit into the working tree and main index.

        Use this when you need the files to actually appear on disk. If that
        would overwrite local work, nothing is changed and an error is raised.
        """
        commit = self._resolve(commit_sha)
        head = self._head()
        fork = self._run("merge-base", head, commit) if head else None
        old = _text(fork.stdout).strip() if fork and fork.returncode == 0 else self._empty_tree()

        # git protects edited and untracked files, but not ignored ones.
        added = self._git(
            "diff-tree", "-r", "-z", "--no-renames", "--name-only", "--diff-filter=A", old, commit
        )
        tracked = set(self._git("ls-files", "-z").split("\0"))
        for name in filter(None, added.split("\0")):
            folders = [p.as_posix() for p in PurePath(name).parents if p.name]
            in_the_way = [f for f in folders if not (self.repo_path / f).is_dir()]
            for path in [name, *in_the_way]:
                if path not in tracked and os.path.lexists(self.repo_path / path):
                    raise CommitError(f"apply would overwrite a file that is not in git: {path}")

        self._run("update-index", "-q", "--refresh")
        self._git("read-tree", "-m", "-u", old, commit)

    def reset(self) -> None:
        """Clear the ghost index (discard staged changes)."""
        if self._state and self._state.exists():
            # Move it away in one step, so that no other process sees half of it.
            trash = Path(tempfile.mkdtemp(prefix="git-ghost-", dir=self._state.parent))
            try:
                os.rename(self._state, trash / "old")
            finally:
                shutil.rmtree(trash, ignore_errors=True)
        if self.session is None:
            self._state = None

    def close(self) -> None:
        """Clean up the temporary index. A session is kept."""
        if self.session is None:
            self.reset()

    def __enter__(self) -> "GhostIndex":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
