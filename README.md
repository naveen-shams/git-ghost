# git-ghost

**Atomic, working-tree-free git commits using plumbing commands.**

Commit and push files without changing your checkout. The files in your folder, your staged changes and your current branch all stay as they are.

## Why this exists

`git add` and `git commit` use the one index and the one branch that everybody on a checkout shares, and `git checkout` rewrites the files. That is a problem when:

- A **CI pipeline** generates build artifacts and needs to commit them without disturbing the source checkout
- A **cron job** on a shared server produces a report and commits it, while somebody else has half-finished work there
- **Automated code generation** (protobuf, OpenAPI, etc.) needs to commit generated files in one go
- You need to commit to **another branch** and can't afford to switch
- A **bare repository** or a Docker build has no checked-out files at all

`git-ghost` builds the commit with git's own plumbing commands (`hash-object`, `update-index`, `write-tree`, `commit-tree`) and a separate `GIT_INDEX_FILE`. The technique is an old one that git documents. This tool saves you from scripting it by hand.

## Installation

You need Python 3.10 or newer, and git 2.30 or newer on your PATH. There are no other dependencies.

```bash
pip install git-ghost-cli
```

The package is called `git-ghost-cli`; the command it installs is `git-ghost`. The `gitghost` package on PyPI is a different tool.

## Usage

```bash
# Stage a file from disk, under another name if you like
git-ghost add dist/report.pdf --relpath reports/2024/report.pdf

# Stage inline content, or standard input
git-ghost add-content "build: 2024-12-28T00:00:00Z" BUILD_INFO
./make-report | git-ghost add - --relpath reports/today.txt

# Stage a deletion (the file on disk stays)
git-ghost remove old/deprecated.txt

# Review what's staged
git-ghost status
git-ghost diff

# Commit (prints the SHA) and push
SHA=$(git-ghost commit -m "chore: update generated report")
git-ghost push "$SHA" main
```

Your local branch does not move. To keep a commit without pushing it, give it a branch: `git branch my-report "$SHA"`. Git eventually cleans up commits that no branch points to.

### Cron job on a shared checkout

```bash
#!/bin/sh
set -e
cd /srv/project
export GIT_GHOST_SESSION=nightly-report    # a staging area of its own
git fetch -q origin
git-ghost reset                            # drop leftovers of a failed run
git-ghost add /tmp/report.pdf --relpath reports/latest.pdf --base origin/main
SHA=$(git-ghost commit -m "Nightly report")
git-ghost push "$SHA" main
```

`--base` says which commit to build on. Without it, that is `HEAD`, which goes stale on a checkout that nobody pulls. If the report did not change, `commit` stops with "Nothing staged to commit" and exit code 1, like `git commit`.

### GitHub Actions

The job needs `permissions: contents: write`.

```yaml
- name: Commit build artifact
  run: |
    git-ghost add output/manifest.json --relpath "manifests/$(git rev-parse --short HEAD).json"
    SHA=$(git-ghost commit -m "build: $(git rev-parse --short HEAD)" --author "ci-bot <ci-bot@example.com>")
    git-ghost push "$SHA" main
```

### Python API

```python
from pathlib import Path
from git_ghost import GhostIndex

with GhostIndex(Path("/path/to/repo")) as ghost:      # or GhostIndex(path, base="origin/main")
    ghost.add_file(b"port: 8080\n", "config/prod.yaml")
    ghost.add_file_from_disk(Path("generated/service.pb.go"), "pkg/service.pb.go")
    print(ghost.status())    # [('A', 'config/prod.yaml'), ('A', 'pkg/service.pb.go')]
    sha = ghost.commit("chore: regenerate")
    ghost.push(sha, "main")
```

Each `GhostIndex` has its own temporary index, so several can work at the same time. A second `commit()` builds on the first.

## Command reference

| Command | Description |
|---|---|
| `git-ghost add <file>` | Stage a file from disk, or `-` for standard input |
| `git-ghost add-content <content> <path>` | Stage inline text |
| `git-ghost remove <path>` | Stage a file deletion |
| `git-ghost status` | Show staged changes |
| `git-ghost diff` | Show a unified diff of staged changes |
| `git-ghost commit -m <msg>` | Create the commit and print its SHA. `--author "Name <email>"` is optional |
| `git-ghost push <sha> [branch]` | Push to a branch on `origin` (default: the current branch) |
| `git-ghost apply <sha>` | Put the commit's changes into your working tree and index |
| `git-ghost reset` | Discard all staged changes |

`git-ghost -C <path> <command>` works on another repository. `add`, `add-content` and `remove` accept `--base <commit or branch>`. `add` and `add-content` accept `--mode 100755` for executables.

## Good to know

- **Only `apply` changes your files.** It refuses if that would overwrite local work, including files that git ignores.
- **Paths count from the top of the repository**, except the file you give to `add`, which is an ordinary path on disk. A file from outside the repository goes to the top folder unless you use `--relpath`.
- **Commit hooks and commit signing do not run**, because `commit-tree` skips them. If a pre-commit hook guards your repository, for example against secrets, it will not see these commits. Push hooks do run.
- **Files from disk are stored as `git add` would store them**, with line-ending conversion and filters such as LFS. Inline content and standard input are stored byte for byte.
- **Pushes are never forced.** If the branch has moved on, git rejects the push and nothing is lost.

## How it works

```
content → git hash-object -w                      a blob in .git/objects
        → git update-index (GIT_INDEX_FILE=ghost)  staged in a separate index
        → git write-tree                           a tree
        → git commit-tree -p <base>                a commit
        → git push origin <sha>:refs/heads/main
```

On the command line, the separate index lives in `.git/git-ghost/` until you commit or reset. Your main index, `.git/index`, is not touched.

## Development

```bash
pip install -e ".[dev]"
pytest
```

MIT license.
