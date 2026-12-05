# claude-memfold

Keeps Claude Code's auto memory in one private git repository, so every machine sees the same memories and every change is a diff.

memfold is not a memory system of its own. It does not change what Claude remembers or how. It moves the folder Claude Code already writes into a git repository, and keeps that repository in sync.

Version 0.1.0.

> **Lightly tested.** One person has used it on two Macs since December 2026, with twelve unit tests. It runs on macOS; Linux should work (it locks with `fcntl`) but is untested. It moves your memory folders, so read **Undo** before you link anything.

## How it works

- **Two repositories.** This one holds the tool. A *store* of your own holds the memories, one folder per project:
  ```
  memfold-store/
  ├── .gitattributes        # MEMORY.md merges by union
  └── projects/
      └── my-project/
          ├── MEMORY.md
          └── feedback_terse_reports.md
  ```
- **The store must be a private repository.** `sync` commits and pushes everything in it, and memfold does not check where `origin` points.
- **Linking.** `memfold link` replaces `~/.claude/projects/<slug>/memory` with a symlink to the project's store folder. The slug is the project's absolute path with every character other than a letter or digit turned into `-`, which is how Claude Code names these folders.
  - The slug comes from the repo's main checkout, so its worktrees and subfolders share its memory, and `link` refuses them.
  - Claude Code shortens a slug over 200 characters with a hash and memfold does not, so `link` cannot find such a project's folder; `--force` would link the wrong one.
  - Claude Code's `autoMemoryDirectory` setting is not used. It is ignored in a project's checked-in `.claude/settings.json`, so it cannot serve every machine from one line.
- **Sync.** `memfold sync` commits the store, runs `git pull --rebase`, and pushes. Run from session hooks, it never blocks a session; on trouble it prints one line.
- **One shared file.** Every memory is its own file, so two machines rarely touch the same one. `MEMORY.md` is the exception. It merges by union, and `memfold index` then rebuilds it from the files:
  - each existing line is kept once
  - a line whose file is gone is dropped
  - a file with no line gets one from its frontmatter `name` and `description`

## What can go wrong

- **Two machines change the same memory file differently** (an edit against an edit, or against a delete). The pull is aborted, both machines keep their own commits, nothing is pushed, and every sync after that reports `pull failed`. Settle it by hand in the store: `git pull --rebase`, fix the file, `git rebase --continue`.
- **A sync is killed mid-pull**, for instance by a hook timeout. The store is left mid-rebase. Every later sync refuses with `stopped: a rebase is in progress`, and `memfold status` says `STOPPED`. Settle it by hand. A plain `git rebase --abort` keeps your commit but drops any memory written since, so finish the rebase instead.
- **A sync is killed during `git add` or `git commit`.** Git's `.git/index.lock` is left in the store. Every later sync refuses with `stopped: git's index lock is left behind`, naming the file, and `memfold status` says `STOPPED`. memfold never removes the lock, because a git you run in the store by hand holds the same file: once no git is running there, delete it.
- **`MEMORY.md` grows past 200 lines.** Claude Code loads only the first 200, so later memories stop loading. Sync warns when this happens.
- **Two projects share a folder name.** They share a store folder unless you `link --name` one of them.

## Requirements

Python 3.9 or later (standard library only), git, and Claude Code with auto memory on.

## Install

```bash
git clone https://github.com/stephenholtz/claude-memfold ~/repos/claude-memfold
ln -s ~/repos/claude-memfold/memfold.py ~/.local/bin/memfold
ln -s ~/repos/claude-memfold/skill ~/.claude/skills/memfold
```

Make an empty **private** repository for the store, and clone it to `~/repos/memfold-store` (or set `MEMFOLD_STORE`).

Add the hooks to `~/.claude/settings.json`:

```json
"hooks": {
  "SessionStart": [{"hooks": [{"type": "command", "command": "memfold sync --hook", "timeout": 20}]}],
  "SessionEnd": [{"hooks": [{"type": "command", "command": "memfold sync --hook", "timeout": 20}]}]
}
```

## Quickstart

Close the project's sessions first. Then link it on the first machine, and its memories move into the store:

```bash
memfold link ~/repos/my-project
memfold sync
```

On each other machine, sync first so the store already holds the first machine's memories:

```bash
memfold sync
memfold link ~/repos/my-project
memfold sync
```

A second machine's memories join the first's.

`link` checks everything before it writes anything. It refuses in four cases:
- two files share a name but have different text
- a `memory.before-memfold` backup already exists
- Claude Code has no folder for the project (pass `--force` to link it anyway)
- the path is a worktree or a subfolder of a git repo (link the main checkout)

`memfold status` shows each project's memory count and index health, anything unpushed, and a store that is stuck. In a session, `/memfold audit` sorts memories into what stays in memory and what belongs in the project's own docs.

## Undo

To undo a link on one machine, with the project's sessions closed:

```bash
cd ~/.claude/projects/<slug>
rm memory                                    # the symlink
cp -R ~/repos/memfold-store/projects/my-project memory
rm -r memory.before-memfold                  # the pre-link copy, once you are happy
```

Copy from the store, not from `memory.before-memfold`. The backup holds only what existed at link time, and the store also has everything written since.

## Example

Two machines, one project. The laptop remembers `feedback_terse_reports.md`, and the desktop remembers `project_release_freeze.md`. After a link and a sync on each, both machines have both files, and `MEMORY.md` reads:

```
- [Terse reports](feedback_terse_reports.md) — how long a report should be
- [project_release_freeze](project_release_freeze.md) — no merges to main until the 2.0 tag
```

The first line keeps the title someone wrote by hand. The second was built from the file's frontmatter.

## Tests

```bash
python3 -m unittest discover tests
```

The tests cover:
- the index rebuild
- two machines merging different memories
- an edit-against-delete conflict
- a store left mid-rebase, and one with a left `index.lock`
- the over-limit `MEMORY.md` warning
- the slug rule
- `link`'s move, its rerun and its refusals, a worktree's included

A pre-commit hook in `hooks/` refuses to commit a memory into this repository. Turn it on in your clone with `git config core.hooksPath hooks`.

## License

MIT
