"""Exercise the evaluator with disposable local Git objects and a fake compiler."""

import os
import subprocess

import pytest

from playtester.eval_stage import build_target


@pytest.fixture
def recipe(tmp_path, monkeypatch):
    repo, suite, work = (tmp_path / p for p in ("repo", "suite", "run-6fe7db9"))
    for directory in (repo, suite, work):
        directory.mkdir()
    log = suite / "build.log"
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Fixture")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "fixture@example.invalid")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    git("init", "-q")
    (repo / "couchmix.json").write_text("{}")
    (repo / "private.txt").write_text("original\n")
    git("add", "couchmix.json", "private.txt")
    pin = git("commit-tree", git("write-tree"), "-m", "pinned")
    (repo / "private.txt").write_text("local edits\n")
    deps = repo / "node_modules"
    (deps / ".bin").mkdir(parents=True)
    (deps / "tool").write_text("pristine")
    (deps / ".bin/tool").symlink_to("../tool")
    (suite / "case.patch").write_text(
        "--- a/private.txt\n+++ b/private.txt\n@@ -1 +1 @@\n-original\n+patched\n"
    )
    (suite / "build.py").write_text("""
from pathlib import Path
assert not Path('.git').exists()
link = Path('node_modules/.bin/tool')
assert link.is_symlink()
link.write_text('cache')
assert Path('node_modules/tool').read_text() == 'cache'
Path('dist').mkdir()
Path('dist/index.html').write_text(Path('private.txt').read_text())
print("private build log")
""")
    game = {
        "repo": str(repo),
        "commit": pin,
        "copy": ["node_modules"],
        "build": ["{python}", "{suite}/build.py"],
        "package": {"dist": ".", "couchmix.json": "couchmix.json"},
    }
    return suite, game, {"patch": "case.patch"}, work, log


@pytest.mark.parametrize("clean", [True, False])
def test_only_pinned_runnable_bundle_survives(recipe, clean, monkeypatch):
    suite, game, case, work, log = recipe
    repo = suite.parent / "repo"
    monkeypatch.setenv("GIT_WORK_TREE", str(repo))
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    target = build_target(suite, game, {} if clean else case, work, log)
    assert list(work.iterdir()) == [target] == [work / "target"]
    assert {p.name for p in target.iterdir()} == {"index.html", "couchmix.json"}
    assert (target / "index.html").read_text() == ("original\n" if clean else "patched\n")
    assert (repo / "private.txt").read_text() == "local edits\n"
    assert (repo / "node_modules/tool").read_text() == "pristine"
    assert "private build log" in log.read_text()


def test_failed_compile_leaves_no_patch_or_package(recipe):
    _, game, _, work, _ = recipe
    game["build"] = ["{python}", "-c", "raise SystemExit(17)"]
    with pytest.raises(subprocess.CalledProcessError):
        build_target(*recipe)
    assert not list(work.iterdir())


def test_rejects_tree_id_as_commit_pin(recipe):
    _, game, _, work, _ = recipe
    game["commit"] = subprocess.check_output(
        ["git", "rev-parse", f"{game['commit']}^{{tree}}"], cwd=game["repo"], text=True
    ).strip()
    with pytest.raises(ValueError, match="must be a commit"):
        build_target(*recipe)
    assert not list(work.iterdir())


@pytest.mark.parametrize(
    "bad", ["ref", "patch", "root", "dest", "source", "link", "dependency", "source_map"]
)
def test_build_rejects_unpinned_or_leaking_inputs(recipe, bad):
    suite, game, case, work, _ = recipe
    repo = suite.parent / "repo"
    if bad == "ref":
        game["commit"] = "HEAD"
    if bad == "patch":
        case["patch"] = "../repo/private.txt"
    if bad == "root":
        game["package"] = {".": "."}
    if bad == "dest":
        game["package"]["dist"] = "../other"
    if bad == "source":
        game["package"]["../../repo/private.txt"] = "secret"
    if bad == "link":
        with (suite / "build.py").open("a") as out:
            out.write("Path('dist/secret').symlink_to('../private.txt')\n")
    if bad == "source_map":
        with (suite / "build.py").open("a") as out:
            out.write("Path('dist/main.js.map').touch()\n")
    if bad == "dependency":
        dep = repo / "node_modules/.bin/tool"
        dep.unlink()
        dep.symlink_to(repo / "node_modules/tool")
    with pytest.raises(ValueError):
        build_target(*recipe)
    assert not list(work.iterdir())
    assert (repo / "node_modules/tool").read_text() == "pristine"


def test_rejects_nonempty_or_in_checkout_workspace(recipe):
    suite, game, case, work, log = recipe
    nested = suite.parent / "repo/artifacts"
    nested.mkdir()
    (work / "keep").touch()
    for folder in (work, nested):
        with pytest.raises(ValueError, match="workspace"):
            build_target(suite, game, case, folder, log)
    assert (work / "keep").exists() and not list(nested.iterdir())
