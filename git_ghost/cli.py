"""CLI entry point for git-ghost."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .ghost import GhostIndex
from .errors import GhostError
from . import __version__

HELP = """\
Commit and push files without touching your working folder or current branch.

Prepare a commit:
  add           Add a file from disk, or from standard input
  add-content   Add a file from text that you type
  remove        Delete a file in the commit, but keep it on disk
  reset         Discard everything prepared so far

Check it:
  status        List the prepared files
  diff          Show the prepared changes line by line

Save and share it:
  commit        Create the commit and print its ID
  push          Send a commit to a branch on origin
  apply         Copy a commit's changes into your working folder
"""

EPILOG = """\
example:
  git-ghost add report.pdf --relpath reports/latest.pdf
  git-ghost commit -m "Update report"
  git-ghost push <commit ID> main

Run 'git-ghost <command> --help' for details about one command.
Several jobs in one repository? Give each its own GIT_GHOST_SESSION name.
"""


def main() -> None:
    # Same bytes on every system: UTF-8 and plain newlines, like git itself.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="surrogateescape", newline="\n")

    parser = argparse.ArgumentParser(
        prog="git-ghost",
        usage="git-ghost [-C REPO] <command> [options]",
        description=HELP,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.color = False    # Python 3.14 colors the help
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "-C", "--repo",
        default=".",
        help="Path to the git repository (default: current directory)",
    )

    # The commands are listed in HELP, in groups, which argparse cannot do itself.
    sub = parser.add_subparsers(
        dest="command", metavar="command", prog="git-ghost", help=argparse.SUPPRESS
    )

    def command(name: str, description: str, example: str, **kwargs) -> argparse.ArgumentParser:
        command_parser = sub.add_parser(
            name,
            description=description,
            epilog=f"example:\n  git-ghost {name}{example}",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            **kwargs,
        )
        command_parser.color = False
        return command_parser

    staging = argparse.ArgumentParser(add_help=False)
    staging.add_argument("--base", help="Commit or branch to build on (default: HEAD)")
    mode_help = "File mode, such as 100755 (default: as it is now, or 100644 if new)"

    # add
    p_add = command(
        "add",
        "Add a file to the next ghost commit. Your own staged changes stay as they are.",
        " dist/report.pdf --relpath reports/latest.pdf",
        parents=[staging],
    )
    p_add.add_argument("path", help="File path (read from disk) or '-' for stdin")
    p_add.add_argument("--relpath", help="Path to give the file in the repo")
    p_add.add_argument("--mode", help=mode_help)

    # add-content
    p_addc = command(
        "add-content",
        "Add a file to the next ghost commit from text, without creating it on disk.",
        ' "version 1.2" VERSION.txt',
        parents=[staging],
    )
    p_addc.add_argument("content", help="Text to put in the file")
    p_addc.add_argument("path", help="Path of the file in the repo")
    p_addc.add_argument("--mode", help=mode_help)

    # remove
    p_rm = command(
        "remove",
        "Delete a file in the next ghost commit. The file on your disk stays.",
        " old/notes.txt",
        parents=[staging],
    )
    p_rm.add_argument("path", help="Path of the file in the repo")

    # status
    command(
        "status",
        "List the files prepared for the next ghost commit.\n"
        "A = added, M = modified, D = deleted.",
        "",
    )

    # diff
    command("diff", "Show the changes prepared for the next ghost commit, line by line.", "")

    # commit
    p_commit = command(
        "commit",
        "Create a commit from the prepared changes and print its ID.\n"
        "Your current branch does not move. Use the ID with 'push' or 'apply'.",
        ' -m "Update report"',
    )
    p_commit.add_argument("-m", "--message", required=True, help="Commit message")
    p_commit.add_argument("--author", help='Author as "Name <email>"')

    # push
    p_push = command(
        "push",
        "Send a commit to a branch on origin. Never forced: if the branch has moved on,\n"
        "the push is refused and nothing is lost.",
        " 1a2b3c4 main",
    )
    p_push.add_argument("commit", help="Commit ID printed by 'commit'")
    p_push.add_argument("ref", nargs="?", default="HEAD", help="Remote branch (default: the current one)")

    # apply
    p_apply = command(
        "apply",
        "Copy a commit's changes into your working folder and git's staging area.\n"
        "The only command that changes your files. It refuses to overwrite local work.",
        " 1a2b3c4",
    )
    p_apply.add_argument("commit", help="Commit ID printed by 'commit'")

    # reset
    command("reset", "Discard everything prepared for the next ghost commit. Your files stay.", "")

    args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        sys.exit(2)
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
