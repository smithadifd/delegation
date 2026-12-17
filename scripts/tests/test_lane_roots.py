"""Unit tests for scripts/lane_roots.py, the lane worktree-root registry."""
import multiprocessing
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import lane_roots  # noqa: E402

HELPER = HERE.parent / "lane_roots.py"
GIT_ENV = dict(
    os.environ,
    GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
    GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
    GIT_ALLOW_PROTOCOL="file",
)


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, env=GIT_ENV,
                   capture_output=True)


def make_clone(base):
    """A normal clone with one commit; returns its realpath."""
    clone = Path(base).resolve() / "clone"
    clone.mkdir()
    git(clone, "init", "-q", "-b", "main")
    git(clone, "commit", "-q", "--allow-empty", "-m", "init")
    return clone


def add_worktree(clone, name):
    wt = clone.parent / name
    git(clone, "worktree", "add", "-q", "-b", name, str(wt))
    return wt.resolve()


def run(*args):
    return subprocess.run(
        [sys.executable, "-I", str(HELPER), *args], capture_output=True, text=True,
        env=GIT_ENV,
    )


def reg(scratch, path, branch="b"):
    return run("register", "--scratch", str(scratch), "--path", str(path), "--branch", branch)


class LaneRoots(unittest.TestCase):
    def test_register_then_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            clone = make_clone(d)
            wt = add_worktree(clone, "a")
            self.assertEqual(reg(d, wt).stdout.strip(), "added")
            self.assertEqual(reg(d, wt).stdout.strip(), "exists")
            lines = (Path(d) / "lane-roots.tsv").read_text().splitlines()
            self.assertEqual(lines[0], "path\trepo\tbranch\tcreated_at")
            self.assertEqual(len(lines), 2)
            fields = lines[1].split("\t")
            self.assertEqual(fields[:3], [str(wt), str(clone), "b"])

    def test_distinct_paths_each_get_a_row(self):
        with tempfile.TemporaryDirectory() as d:
            clone = make_clone(d)
            for name in ("a", "b"):
                reg(d, add_worktree(clone, name))
            self.assertEqual(len(run("list", "--scratch", d).stdout.splitlines()), 2)

    def test_rejects_relative_path_and_tabs(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(reg(d, "rel").returncode, 2)
            self.assertEqual(reg(d, "/w/a\tb").returncode, 2)
            self.assertFalse((Path(d) / "lane-roots.tsv").exists())

    def refused(self, d, path, name):
        done = reg(d, path)
        self.assertEqual(done.returncode, 2)
        self.assertIn(name, done.stderr)
        self.assertFalse((Path(d) / "lane-roots.tsv").exists())

    def test_worktree_subdir_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            wt = add_worktree(make_clone(d), "a")
            (wt / "sub").mkdir()
            self.refused(d, wt / "sub", "lane_roots_not_linked_worktree")

    def test_primary_checkout_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            self.refused(d, make_clone(d), "lane_roots_not_linked_worktree")

    def test_non_git_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            plain = Path(d).resolve() / "plain"
            plain.mkdir()
            self.refused(d, plain, "lane_roots_not_linked_worktree")

    def test_worktree_of_bare_repo_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            clone = make_clone(d)
            bare = Path(d).resolve() / "r.git"
            subprocess.run(["git", "clone", "-q", "--bare", str(clone), str(bare)],
                           check=True, env=GIT_ENV, capture_output=True)
            wt = Path(d).resolve() / "w1"
            git(bare, "worktree", "add", "-q", str(wt), "main")
            self.refused(d, wt, "lane_roots_bare_repo")

    def test_submodule_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d).resolve()
            (base / "src").mkdir()
            src = make_clone(base / "src")
            (base / "super").mkdir()
            sup = make_clone(base / "super")
            subprocess.run(
                ["git", "-C", str(sup), "-c", "protocol.file.allow=always",
                 "submodule", "add", "-q", str(src), "mod"],
                check=True, env=GIT_ENV, capture_output=True)
            self.refused(d, sup / "mod", "lane_roots_submodule")


def _worker(args):
    scratch, path, barrier = args
    # Skip the per-path git probing (covered by the tests above) so every
    # worker reaches the locked section together and the rounds stay cheap.
    lane_roots.resolve_repo = lambda _path: "/repo"
    barrier.wait()
    return lane_roots.register(scratch, path, "b")


class LaneRootsLock(unittest.TestCase):
    def test_parallel_registrations_keep_every_row_intact(self):
        # One round races only sometimes without the lock, so run many rounds
        # against fresh registries; every round must be perfect.
        n, rounds = 8, 20
        with tempfile.TemporaryDirectory() as d:
            clone = make_clone(d)
            paths = [str(add_worktree(clone, "w%d" % i)) for i in range(n)]
            with multiprocessing.Manager() as mgr:
                with multiprocessing.get_context("fork").Pool(n) as pool:
                    for rnd in range(rounds):
                        scratch = Path(d) / ("scratch%d" % rnd)
                        barrier = mgr.Barrier(n)
                        results = pool.map(
                            _worker, [(str(scratch), p, barrier) for p in paths])
                        self.assertEqual(results, ["added"] * n)
                        lines = (scratch / "lane-roots.tsv").read_text().splitlines()
                        self.assertEqual(lines.count(lane_roots.HEADER), 1)
                        self.assertEqual(len(lines), n + 1)
                        self.assertEqual(
                            sorted(l.split("\t")[0] for l in lines[1:]), sorted(paths))
                        for line in lines[1:]:
                            self.assertEqual(len(line.split("\t")), 4)


if __name__ == "__main__":
    unittest.main()
