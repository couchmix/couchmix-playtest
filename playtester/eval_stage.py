"""Build a blind evaluation package from a trusted local recipe and a pinned Git commit."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


def _child(root: Path, name: str, *, allow_root=False) -> Path:
    path = root / name
    if (
        Path(name).is_absolute()
        or ".." in Path(name).parts
        or path.resolve() != path
        or (path == root and not allow_root)
    ):
        raise ValueError(f"Expected a relative path without links or traversal: {name!r}")
    return path


def _check_tree(root: Path, *, package=False):
    for item in root.rglob("*"):
        # Copied tools often need relative links, e.g. .bin scripts.
        if item.is_symlink() and (
            package or item.readlink().is_absolute() or not item.resolve().is_relative_to(root)
        ):
            raise ValueError(f"Unsafe link in staged files: {item}")
        if package and (item.name in {"src", ".git", "node_modules"} or item.suffix == ".map"):
            raise ValueError(f"Source or dependencies in runnable package: {item}")


def _package(src: Path, files: dict, bundle: Path):
    bundle.mkdir()
    for name, destination in files.items():
        source = _child(src, name)
        if Path(name).parts[0] in {"src", ".git", "node_modules"}:
            raise ValueError(f"Cannot package raw sources or dependencies: {name}")
        dest = _child(bundle, destination, allow_root=source.is_dir())
        dest.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            _check_tree(source, package=True)
            shutil.copytree(source, dest, symlinks=True, dirs_exist_ok=True)
        else:
            shutil.copy2(source, dest)
    _check_tree(bundle, package=True)
    if not (bundle / "couchmix.json").is_file():
        raise ValueError("Missing packaged couchmix.json")


def build_target(suite: Path, game: dict, case: dict, workspace: Path, log: Path) -> Path:
    """Return only the runnable target. Source, patches and build logs stay out of it."""
    repo = Path(game["repo"]).expanduser().resolve(strict=True)
    suite, workspace, log = suite.resolve(), workspace.resolve(), log.resolve()
    if (
        any(workspace.iterdir())
        or workspace.is_relative_to(suite)
        or workspace.is_relative_to(repo)
        or log.is_relative_to(workspace)
        or log.is_relative_to(repo)
        or any((d / ".git").exists() for d in (workspace, *workspace.parents))
    ):
        raise ValueError(
            "Use an empty workspace outside checkouts and the suite, with a private log"
        )
    pin = game["commit"]
    if not re.fullmatch(r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", pin):
        raise ValueError("Pin a full Git commit ID")

    # Drop inherited worktree/index overrides and skip fetching editable LFS masters.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_LFS_SKIP_SMUDGE="1", GIT_NO_REPLACE_OBJECTS="1")
    with tempfile.TemporaryDirectory(dir=workspace) as tmp, log.open("xb") as out:
        src, archive, bundle = (Path(tmp) / name for name in ("src", "tree.tar", "package"))
        src.mkdir()
        options = {"env": env, "stderr": subprocess.STDOUT, "stdout": out}
        kind = subprocess.check_output(
            ["git", "cat-file", "-t", pin], cwd=repo, env=env, stderr=out
        )
        if kind.strip() != b"commit":
            raise ValueError("Pinned object must be a commit")
        subprocess.run(
            ["git", "archive", f"--output={archive}", pin], cwd=repo, check=True, **options
        )
        with tarfile.open(archive) as tree:
            tree.extractall(src, filter="data")
        archive.unlink()
        if patch := case.get("patch"):
            subprocess.run(["git", "apply", _child(suite, patch)], cwd=src, check=True, **options)
        _check_tree(src)
        for name in game.get("copy", []):
            dest = _child(src, name)
            shutil.copytree(_child(repo, name), dest, symlinks=True)
            _check_tree(dest)
        command = [
            arg.replace("{suite}", str(suite)).replace("{python}", sys.executable)
            for arg in game["build"]
        ]
        subprocess.run(command, cwd=src, check=True, **options)
        _package(src, game["package"], bundle)
        target = workspace / "target"
        bundle.rename(target)
    return target
