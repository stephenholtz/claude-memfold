#!/usr/bin/env python3
"""memfold: Claude Code's auto memory as one git store shared across machines.

Each project's memory folder is a folder in the store (`projects/<name>/`), reached by a
symlink from `~/.claude/projects/<slug>/memory`. `sync` commits, pulls and pushes the store; `index`
rebuilds a `MEMORY.md` from the memory files themselves, so the one shared file settles
its own conflicts.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

__version__ = "0.1.0"
STORE = Path(os.environ.get("MEMFOLD_STORE", "~/repos/memfold-store")).expanduser()
INDEX = "MEMORY.md"
INDEX_LOAD_LIMIT = 200  # Claude Code loads only the first 200 lines of MEMORY.md
ENTRY = re.compile(r"^- \[[^\]]*\]\(([^)]+\.md)\)")
GITATTRIBUTES = f"projects/*/{INDEX} merge=union\n"


def projects_dir() -> Path:
    return STORE / "projects"


def frontmatter(path: Path) -> dict[str, str]:
    """Top-level `key: value` pairs of a memory file's YAML frontmatter."""
    text = path.read_text()
    if not text.startswith("---\n"):
        return {}
    head = text[4:].split("\n---", 1)[0]
    fields = {}
    for line in head.splitlines():
        key, sep, value = line.partition(":")
        if sep and not line.startswith(" ") and value.strip():
            value = value.strip()
            try:
                fields[key] = json.loads(value) if value.startswith('"') else value.strip("'")
            except json.JSONDecodeError:
                fields[key] = value.strip('"')
    return fields


def index(folder: Path) -> bool:
    """Rebuild folder/MEMORY.md: keep each existing line once, drop lines whose file is
    gone, and add a line for each memory file that has none. Returns True if it changed."""
    memories = sorted(p.name for p in folder.glob("*.md") if p.name != INDEX)
    index_path = folder / INDEX
    old = index_path.read_text().splitlines() if index_path.exists() else []
    seen, lines = set(), []
    for line in old:
        match = ENTRY.match(line)
        key = match.group(1) if match else line
        if (match and key not in memories) or (key in seen and line.strip()):
            continue
        if not line.strip() and lines and not lines[-1].strip():
            continue
        seen.add(key)
        lines.append(line)
    for name in memories:
        if name not in seen:
            meta = frontmatter(folder / name)
            title = meta.get("name", name.removesuffix(".md"))
            lines.append(f"- [{title}]({name}) — {meta.get('description', '')}".rstrip(" —"))
    new = "\n".join(lines).strip("\n") + "\n" if lines else ""
    if new == "\n".join(old).strip("\n") + "\n" or (not new and not old):
        return False
    index_path.write_text(new)
    return True


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        ["git", "-C", str(STORE), *args], capture_output=True, text=True, check=check, env=env
    )


def locked(seconds: float = 15):
    """Hold a lock on the store, so sessions ending together sync one at a time."""
    handle = open(STORE / ".git" / "memfold.lock", "w")
    deadline = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if time.monotonic() > deadline:
                raise TimeoutError("another memfold sync holds the store")
            time.sleep(0.2)


def ensure_store() -> None:
    projects_dir().mkdir(parents=True, exist_ok=True)
    attributes = STORE / ".gitattributes"
    if not attributes.exists():
        attributes.write_text(GITATTRIBUTES)


def reindex_all() -> None:
    for folder in sorted(p for p in projects_dir().iterdir() if p.is_dir()):
        index(folder)


def commit(message: str) -> bool:
    git("add", "-A", ".gitattributes", "projects")
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        return False
    git("commit", "-q", "-m", message)
    return True


def stuck() -> str:
    """Why the store is not safe to commit to, or '' when it is."""
    git_dir = STORE / ".git"
    if (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists():
        return "a rebase is in progress"
    if (git_dir / "MERGE_HEAD").exists():
        return "a merge is in progress"
    if git("symbolic-ref", "-q", "HEAD", check=False).returncode:
        return "HEAD is detached"
    # Left by a git add or commit killed mid-run. Never removed here: a git someone runs in
    # the store by hand does not take memfold.lock, so a live lock looks the same.
    if (lock := git_dir / "index.lock").exists():
        return f"git's index lock is left behind (if no git is running there, rm {lock})"
    return ""


def first_line(text: str) -> str:
    return next((line for line in text.strip().splitlines() if line.strip()), "")


def oversized() -> list[str]:
    return [
        folder.name for folder in sorted(p for p in projects_dir().iterdir() if p.is_dir())
        if (folder / INDEX).exists() and len((folder / INDEX).read_text().splitlines()) > INDEX_LOAD_LIMIT
    ]


def sync() -> str:
    """Returns '' on success, else one line saying what stopped it. Local commits are never
    discarded: a failed pull is aborted, and the store is left for a person to settle."""
    ensure_store()
    host = socket.gethostname().split(".")[0]
    with locked():
        if reason := stuck():
            return f"stopped: {reason} in {STORE}; settle it by hand (memfold status)"
        reindex_all()
        commit(f"{host}: memory changes")
        has_remote_branch = git("ls-remote", "--heads", "origin", check=False).stdout.strip()
        if has_remote_branch:
            branch = git("symbolic-ref", "--short", "HEAD").stdout.strip()
            pulled = git("pull", "--rebase", "-q", "origin", branch, check=False)
            if pulled.returncode:
                git("rebase", "--abort", check=False)
                return f"pull failed, local commits kept, nothing pushed: {first_line(pulled.stderr)} (memfold status)"
            reindex_all()
            commit(f"{host}: reindex after pull")
        pushed = git("push", "-q", "-u", "origin", "HEAD", check=False)
        if pushed.returncode:
            return f"push failed: {first_line(pushed.stderr)}"
    return ""


def slug(project: Path) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(project))


def main_checkout(project: Path) -> Path | None:
    """The git repo's main checkout, which is where Claude Code keeps the memory of every
    worktree and subfolder of it; None outside git, and for a submodule."""
    common = subprocess.run(["git", "-C", str(project), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True)
    if common.returncode:
        return None
    common_dir = Path(common.stdout.strip())
    return common_dir.resolve().parent if common_dir.name == ".git" else None


def link(project: Path, name: str | None = None, force: bool = False) -> list[str]:
    """Point a project's memory at its store folder, merging any memory it already has.
    Every check runs before anything is written."""
    project = project.resolve()
    root = main_checkout(project)
    if root and root != project:
        raise SystemExit(f"Claude Code keeps this repo's memory under {root}: memfold link {root}")
    target = projects_dir() / (name or project.name)
    old = Path.home() / ".claude" / "projects" / slug(project) / "memory"
    backup = old.with_name("memory.before-memfold")

    if old.is_symlink():
        if old.resolve() != target.resolve():
            raise SystemExit(f"{old} already links to {old.resolve()}")
        return []
    if not old.parent.is_dir() and not force:
        raise SystemExit(
            f"no Claude Code folder at {old.parent}: has a session run in {project}? "
            "(--force links it anyway)"
        )
    if old.is_dir():
        if backup.exists():
            raise SystemExit(f"{backup} already exists: move it aside first")
        clashes = [
            p.name for p in old.glob("*.md")
            if p.name != INDEX and (target / p.name).exists()
            and (target / p.name).read_text() != p.read_text()
        ]
        if clashes:
            raise SystemExit(f"same name, different text in {old} and {target}: {', '.join(clashes)}")

    done = []
    ensure_store()
    target.mkdir(exist_ok=True)
    if old.is_dir():
        for memory in old.glob("*.md"):
            if memory.name != INDEX:
                shutil.copy2(memory, target / memory.name)
        if (old / INDEX).exists():
            merged = (target / INDEX).read_text() if (target / INDEX).exists() else ""
            (target / INDEX).write_text(merged + (old / INDEX).read_text())
        old.rename(backup)
        done.append(f"moved {old} to {backup}, its memories copied into {target}")
    old.parent.mkdir(parents=True, exist_ok=True)
    old.symlink_to(target)
    done.append(f"linked {old} -> {target}")
    index(target)
    return done


def status() -> list[str]:
    ensure_store()
    report = []
    for folder in sorted(p for p in projects_dir().iterdir() if p.is_dir()):
        memories = [p for p in folder.glob("*.md") if p.name != INDEX]
        index_path = folder / INDEX
        lines = index_path.read_text().splitlines() if index_path.exists() else []
        listed = {m.group(1) for line in lines if (m := ENTRY.match(line))}
        unlisted = sorted({p.name for p in memories} - listed)
        row = f"{folder.name}: {len(memories)} memories, {INDEX} {len(lines)} lines"
        if len(lines) > INDEX_LOAD_LIMIT:
            row += f" (over the {INDEX_LOAD_LIMIT}-line load limit)"
        if unlisted:
            row += f"; not in {INDEX}: {', '.join(unlisted)}"
        report.append(row)
    if reason := stuck():
        report.append(f"STOPPED: {reason}; sync will not run until it is settled by hand")
    changed = git("status", "--porcelain", check=False).stdout.splitlines()
    behind = git("rev-list", "--count", "HEAD..@{u}", check=False).stdout.strip()
    if behind and behind != "0":
        report.append(f"store is {behind} commits behind its last fetch of origin")
    ahead = git("rev-list", "--count", "@{u}..HEAD", check=False).stdout.strip() or "?"
    last = git("log", "-1", "--format=%cr by %s", check=False).stdout.strip() or "never"
    report.append(f"store: {len(changed)} uncommitted, {ahead} unpushed, last commit {last}")
    links = sorted(
        p.parent.name for p in (Path.home() / ".claude" / "projects").glob("*/memory")
        if p.is_symlink() and STORE.resolve() in p.resolve().parents
    )
    report.append(f"linked here: {', '.join(links) or 'none'}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="memfold", description=__doc__.splitlines()[0])
    parser.add_argument("--version", action="version", version=f"memfold {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    sync_parser = commands.add_parser("sync", help="commit, pull --rebase, reindex, push")
    sync_parser.add_argument("--hook", action="store_true", help="never fail; one line on trouble")
    index_parser = commands.add_parser("index", help="rebuild MEMORY.md files")
    index_parser.add_argument("names", nargs="*", help="project folders (default: all)")
    link_parser = commands.add_parser("link", help="point a project's memory at the store")
    link_parser.add_argument("project", type=Path)
    link_parser.add_argument("--name", help="store folder name (default: the project folder's)")
    link_parser.add_argument("--force", action="store_true", help="link even if no Claude Code folder exists yet")
    commands.add_parser("status", help="counts, index health, unpushed changes, links")
    args = parser.parse_args(argv)

    if args.command == "sync":
        big = []
        try:
            trouble = sync()
            big = oversized()
        except Exception as error:  # a hook must never stop a session
            if not args.hook:
                raise
            trouble = f"{type(error).__name__}: {error}"
        out = sys.stdout if args.hook else sys.stderr
        if trouble:
            print(f"memfold: sync {trouble}", file=out)
        if big:
            print(f"memfold: warning: MEMORY.md past {INDEX_LOAD_LIMIT} lines, so its last lines never load: "
                  f"{', '.join(big)}", file=out)
        return 0 if args.hook or not trouble else 1
    if args.command == "index":
        folders = [projects_dir() / n for n in args.names] or [
            p for p in projects_dir().iterdir() if p.is_dir()
        ]
        for folder in folders:
            if index(folder):
                print(f"rebuilt {folder / INDEX}")
    elif args.command == "link":
        print("\n".join(link(args.project, args.name, args.force)) or "already linked")
    elif args.command == "status":
        print("\n".join(status()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
