import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import memfold  # noqa: E402


def memory(name: str, description: str, body: str = "A fact.") -> str:
    return f'---\nname: {name}\ndescription: "{description}"\nmetadata:\n  type: feedback\n---\n\n{body}\n'


def run(*args: str, cwd: Path) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


class TempHome(unittest.TestCase):
    """A fake home with a bare remote and a store clone, so nothing real is touched."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.tmp)]))
        self.remote = self.tmp / "remote.git"
        run("git", "init", "-q", "--bare", "-b", "main", str(self.remote), cwd=self.tmp)
        env = {"HOME": str(self.tmp), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def clone(self, name: str) -> Path:
        path = self.tmp / name
        run("git", "clone", "-q", str(self.remote), str(path), cwd=self.tmp)
        run("git", "checkout", "-q", "-B", "main", cwd=path)
        return path

    def use(self, store: Path):
        return mock.patch.object(memfold, "STORE", store)


class IndexTest(TempHome):
    def test_keeps_hand_lines_drops_missing_adds_new_and_dedupes(self):
        folder = self.tmp / "p"
        folder.mkdir()
        (folder / "a.md").write_text(memory("a", "about a"))
        (folder / "b.md").write_text(memory("b", "about b"))
        (folder / "MEMORY.md").write_text(
            "- [Hand title for a](a.md) — when doing a\n"
            "- [Gone](gone.md) — deleted\n"
            "- [Hand title for a](a.md) — when doing a\n"  # what a union merge leaves
        )
        self.assertTrue(memfold.index(folder))
        self.assertEqual(
            (folder / "MEMORY.md").read_text(),
            "- [Hand title for a](a.md) — when doing a\n- [b](b.md) — about b\n",
        )
        self.assertFalse(memfold.index(folder))


class SyncTest(TempHome):
    def test_two_machines_merge_their_memories_and_index(self):
        laptop, lab = self.clone("laptop"), self.clone("lab")
        with self.use(laptop):
            folder = laptop / "projects" / "proj"
            folder.mkdir(parents=True)
            (folder / "one.md").write_text(memory("one", "first"))
            self.assertEqual(memfold.sync(), "")
        with self.use(lab):
            folder = lab / "projects" / "proj"
            folder.mkdir(parents=True)
            (folder / "two.md").write_text(memory("two", "second"))
            self.assertEqual(memfold.sync(), "")
        with self.use(laptop):
            self.assertEqual(memfold.sync(), "")
        for store in (laptop, lab):
            index = (store / "projects" / "proj" / "MEMORY.md").read_text()
            self.assertEqual(sorted(index.splitlines()),
                             ["- [one](one.md) — first", "- [two](two.md) — second"])
        self.assertTrue((laptop / "projects" / "proj" / "two.md").exists())

    def two_synced_machines(self):
        laptop, lab = self.clone("laptop"), self.clone("lab")
        folder = laptop / "projects" / "proj"
        folder.mkdir(parents=True)
        (folder / "shared.md").write_text(memory("shared", "both see it"))
        with self.use(laptop):
            self.assertEqual(memfold.sync(), "")
        with self.use(lab):
            self.assertEqual(memfold.sync(), "")
        return laptop, lab

    def remote_head(self) -> str:
        return subprocess.run(["git", "-C", str(self.remote), "rev-parse", "main"],
                              capture_output=True, text=True, check=True).stdout.strip()

    def test_edit_against_delete_keeps_both_sides_and_pushes_nothing(self):
        laptop, lab = self.two_synced_machines()
        (lab / "projects" / "proj" / "shared.md").unlink()
        with self.use(lab):
            self.assertEqual(memfold.sync(), "")
        (laptop / "projects" / "proj" / "shared.md").write_text(memory("shared", "edited"))
        pushed = self.remote_head()
        with self.use(laptop):
            trouble = memfold.sync()
            self.assertIn("pull failed, local commits kept", trouble)
            self.assertNotIn("\n", trouble)
            self.assertEqual(memfold.stuck(), "")
        self.assertEqual(self.remote_head(), pushed)
        self.assertIn("edited", (laptop / "projects" / "proj" / "shared.md").read_text())

    def test_an_index_past_the_load_limit_warns_and_still_succeeds(self):
        laptop = self.clone("laptop")
        folder = laptop / "projects" / "proj"
        folder.mkdir(parents=True)
        for i in range(memfold.INDEX_LOAD_LIMIT + 1):
            (folder / f"m{i}.md").write_text(memory(f"m{i}", f"memory {i}"))
        stderr = io.StringIO()
        with self.use(laptop), contextlib.redirect_stderr(stderr):
            self.assertEqual(memfold.main(["sync"]), 0)
        self.assertIn("past 200 lines", stderr.getvalue())
        self.assertEqual(self.remote_head(), subprocess.run(
            ["git", "-C", str(laptop), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip())

    def test_refuses_a_store_left_mid_rebase(self):
        laptop, lab = self.two_synced_machines()
        (lab / "projects" / "proj" / "shared.md").write_text(memory("shared", "lab's text"))
        with self.use(lab):
            self.assertEqual(memfold.sync(), "")
        (laptop / "projects" / "proj" / "shared.md").write_text(memory("shared", "laptop's text"))
        run("git", "commit", "-qam", "laptop edit", cwd=laptop)
        subprocess.run(["git", "-C", str(laptop), "pull", "-q", "--rebase", "origin", "main"],
                       capture_output=True)  # stops with a conflict, as a killed hook would leave it
        before = subprocess.run(["git", "-C", str(laptop), "status", "--porcelain"],
                                capture_output=True, text=True).stdout
        with self.use(laptop):
            self.assertIn("rebase is in progress", memfold.sync())
            self.assertTrue(any("STOPPED" in line for line in memfold.status()))
        after = subprocess.run(["git", "-C", str(laptop), "status", "--porcelain"],
                               capture_output=True, text=True).stdout
        self.assertEqual(before, after)

    def test_refuses_a_store_with_a_left_index_lock_and_never_removes_it(self):
        laptop, _ = self.two_synced_machines()
        (laptop / "projects" / "proj" / "new.md").write_text(memory("new", "unsynced"))
        lock = laptop / ".git" / "index.lock"
        lock.touch()  # what a sync killed during git add or git commit leaves
        pushed = self.remote_head()
        with self.use(laptop):
            trouble = memfold.sync()
            self.assertIn(str(lock), trouble)
            self.assertNotIn("\n", trouble)
            self.assertTrue(any("STOPPED" in line and "index.lock" in line for line in memfold.status()))
        self.assertTrue(lock.exists())
        self.assertEqual(self.remote_head(), pushed)
        lock.unlink()
        with self.use(laptop):
            self.assertEqual(memfold.sync(), "")
        self.assertNotEqual(self.remote_head(), pushed)


class SlugTest(unittest.TestCase):
    def test_every_non_alphanumeric_becomes_a_dash(self):
        self.assertEqual(memfold.slug(Path("/Users/alex/repos/field-notes.v2")),
                         "-Users-alex-repos-field-notes-v2")


class LinkTest(TempHome):
    def setUp(self):
        super().setUp()
        self.store = self.clone("store")
        self.project = self.tmp / "repos" / "proj"
        self.project.mkdir(parents=True)
        self.old = self.tmp / ".claude" / "projects" / memfold.slug(self.project.resolve()) / "memory"
        self.old.mkdir(parents=True)
        (self.old / "mine.md").write_text(memory("mine", "a local memory"))
        (self.old / "MEMORY.md").write_text("- [Mine](mine.md) — hand hook\n")

    def test_moves_memories_and_links(self):
        with self.use(self.store):
            memfold.link(self.project)
        target = self.store / "projects" / "proj"
        self.assertTrue(self.old.is_symlink())
        self.assertEqual(self.old.resolve(), target.resolve())
        self.assertEqual((target / "MEMORY.md").read_text(), "- [Mine](mine.md) — hand hook\n")
        self.assertTrue((self.old.parent / "memory.before-memfold" / "mine.md").exists())
        with self.use(self.store):
            self.assertEqual(memfold.link(self.project), [])  # a second run changes nothing

    def test_refuses_before_writing_when_the_backup_exists(self):
        (self.old.parent / "memory.before-memfold").mkdir()
        with self.use(self.store), self.assertRaises(SystemExit):
            memfold.link(self.project)
        self.assertFalse((self.store / "projects").exists())
        self.assertFalse(self.old.is_symlink())

    def test_refuses_a_project_claude_code_has_no_folder_for(self):
        elsewhere = self.tmp / "repos" / "never-opened"
        elsewhere.mkdir()
        with self.use(self.store), self.assertRaises(SystemExit):
            memfold.link(elsewhere)
        self.assertFalse((self.store / "projects").exists())
        with self.use(self.store):
            self.assertTrue(memfold.link(elsewhere, force=True))

    def test_refuses_a_worktree_and_a_subfolder(self):
        # Claude Code keeps a repo's memory under its main checkout, so a worktree's or a
        # subfolder's own memory folder would never be read.
        run("git", "init", "-q", "-b", "main", cwd=self.project)
        run("git", "commit", "-q", "--allow-empty", "-m", "first", cwd=self.project)
        worktree = self.project / ".claude" / "worktrees" / "quiet-river"
        run("git", "worktree", "add", "-q", str(worktree), cwd=self.project)
        subfolder = self.project / "docs"
        subfolder.mkdir()
        for path in (worktree, subfolder):
            (self.tmp / ".claude" / "projects" / memfold.slug(path.resolve())).mkdir(parents=True)
            with self.use(self.store), self.assertRaises(SystemExit) as refused:
                memfold.link(path)
            self.assertIn(str(self.project.resolve()), str(refused.exception))
        self.assertFalse((self.store / "projects").exists())
        with self.use(self.store):
            self.assertTrue(memfold.link(self.project))  # the main checkout itself still links

    def test_refuses_a_name_with_different_text(self):
        target = self.store / "projects" / "proj"
        target.mkdir(parents=True)
        (target / "mine.md").write_text(memory("mine", "the other machine's text"))
        with self.use(self.store), self.assertRaises(SystemExit):
            memfold.link(self.project)
        self.assertFalse(self.old.is_symlink())


if __name__ == "__main__":
    unittest.main()
