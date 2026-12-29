"""CLI entry point for git-ghost."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .ghost import GhostIndex
from .errors import GhostError
from . import __version__


def main() -> None:
    # Same bytes on every system: UTF-8 and plain newlines, like git itself.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="surrogateescape", newline="\n")

    parser = argparse.ArgumentParser(
        prog="git-ghost",
        description="Atomic, working-tree-free git commits using plumbing commands.",
        epilog=(
            "Staged changes are kept in a separate index until you commit or reset. "
            "Only 'apply' changes your files. Set GIT_GHOST_SESSION to a name of its "
            "own for each job, if several jobs use the same repository at once."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "-C", "--repo",
        default=".",
        help="Path to the git repository (default: current directory)",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    staging = argparse.ArgumentParser(add_help=False)
    staging.add_argument("--base", help="Commit or branch to build on (default: HEAD)")
    mode_help = "File mode, such as 100755 (default: as it is now, or 100644 if new)"

    # add
    p_add = sub.add_parser("add", parents=[staging], help="Stage file content in the ghost index")
    p_add.add_argument("path", help="File path (read from disk) or '-' for stdin")
    p_add.add_argument("--relpath", help="Override the relative path in the repo")
    p_add.add_argument("--mode", help=mode_help)

    # add-content
    p_addc = sub.add_parser("add-content", parents=[staging], help="Stage inline content in the ghost index")
    p_addc.add_argument("content", help="Content to commit")
    p_addc.add_argument("path", help="Relative path in the repo")
    p_addc.add_argument("--mode", help=mode_help)

    # remove
    p_rm = sub.add_parser("remove", parents=[staging], help="Stage a file deletion")
    p_rm.add_argument("path", help="Path to remove")

    # status
    sub.add_parser("status", help="Show staged changes in the ghost index")

    # diff
    sub.add_parser("diff", help="Show unified diff of staged changes")

    # commit
    p_commit = sub.add_parser("commit", help="Create a commit from staged changes")
    p_commit.add_argument("-m", "--message", required=True, help="Commit message")
    p_commit.add_argument("--author", help='Author as "Name <email>"')

    # push
    p_push = sub.add_parser("push", help="Push a ghost commit to origin")
    p_push.add_argument("commit", help="Commit SHA to push")
    p_push.add_argument("ref", nargs="?", default="HEAD", help="Remote branch (default: the current one)")

    # apply
    p_apply = sub.add_parser("apply", help="Materialize a ghost commit into the working tree")
    p_apply.add_argument("commit", help="Commit SHA to apply")

    # reset
    sub.add_parser("reset", help="Discard all staged changes")

    args = parser.parse_args()
    repo = Path(args.repo)
    base = getattr(args, "base", None)
    session = os.environ.get("GIT_GHOST_SESSION") or "default"

    try:
        with GhostIndex(repo, base, session) as ghost:
            if args.command == "add":
                if args.path == "-":
                    content = sys.stdin.buffer.read()
                    blob = ghost.add_file(content, args.relpath or "stdin.txt", args.mode)
                else:
                    blob = ghost.add_file_from_disk(Path(args.path), args.relpath, args.mode)
                print(f"Staged {blob[:12]}")

            elif args.command == "add-content":
                blob = ghost.add_file(os.fsencode(args.content), args.path, args.mode)
                print(f"Staged {blob[:12]}")

            elif args.command == "remove":
                ghost.remove_file(args.path)
                print(f"Removed {args.path}")

            elif args.command == "status":
                entries = ghost.status()
                if not entries:
                    print("No staged changes.")
                for code, path in entries:
                    print(f" {code}\t{path}")

            elif args.command == "diff":
                d = ghost.diff()
                if d:
                    print(d, end="")
                else:
                    print("No changes.")

            elif args.command == "commit":
                sha = ghost.commit(args.message, args.author)
                ghost.reset()
                print(sha)

            elif args.command == "push":
                out = ghost.push(args.commit, args.ref)
                print(out.strip())

            elif args.command == "apply":
                ghost.apply(args.commit)
                print(f"Applied {args.commit[:12]} to working tree")

            elif args.command == "reset":
                ghost.reset()
                print("Ghost index reset.")

    except (GhostError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
