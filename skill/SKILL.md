---
name: memfold
description: Claude Code's memory as one git store shared across machines. Use when the user types /memfold (status, audit, link, sync), asks whether memory is synced or what is in it, wants a project's memory shared between machines, or asks to sort memories into rules and preferences.
---

# memfold

The store (`$MEMFOLD_STORE`, default `~/repos/memfold-store`) holds one folder per project under `projects/`. A project's memory reaches its folder through a symlink from `~/.claude/projects/<slug>/memory`. Hooks run `memfold sync --hook` at session start and end.

Memories are ordinary files there: read them, edit them, and review a change as a diff.

## `/memfold status`

Run `memfold status` and report it in a few lines:
- each project's count of memories
- any `MEMORY.md` past the 200-line load limit
- a `STOPPED` line: say what is in progress and that the user settles it by hand (README, "What can go wrong"). Never run `git rebase --abort` for them, because it drops memories written since.
- memories missing from the index
- unpushed or uncommitted changes, and when the store last committed

Suggest `memfold sync` only if something is unpushed.

## `/memfold sync`

Run `memfold sync`. If it reports a failed pull or push, show the message. Local commits are kept, so nothing is lost; the next sync retries. Never resolve a conflict by discarding a side: `MEMORY.md` merges by union and is rebuilt by `memfold index`, and any other conflict goes to the user.

## `/memfold audit [project]`

Sort every memory in the project's store folder (or all folders) by one test.
- **A rule about the project or its systems is a policy, and policy belongs in the project's own docs.** That covers where things go, how to commit, safety steps and a machine's traps. Read the project's CLAUDE.md first, to learn which file owns which kind of fact.
- **How the user likes to work with an agent stays in memory.** That covers tone, how to report, and when to ask.

For each memory give one line: keep, move (to which file and heading), merge (with which memory), or delete (why).
- Also flag memories that say the same thing under different names, often from two machines.
- Move, merge or delete nothing without the user's yes on that item.
- A moved memory is folded into its new home, not pasted in, and then deleted from the store.

## `/memfold link <project> [--name NAME]`

Run `memfold link <project path>`, with the main checkout's path: a repo's worktrees and subfolders share its memory, and `link` refuses them.
- It copies the project's existing memories into the store folder, and refuses if a file of the same name holds different text.
- It keeps the old folder as `memory.before-memfold` and leaves a symlink in its place.
- It checks everything before it writes anything, and refuses when a backup already exists or Claude Code has no folder for the project.

Ask the user to close the project's sessions first, and afterwards run `memfold sync`. On a second machine, run the same command after a sync, so the store already holds the first machine's memories.
