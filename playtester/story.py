"""Find a game's player-facing text and keep track of what was read and what was seen in play.

Reads string literals, text files and exported Godot packs without writing to the game.
Text painted into pictures, or built from pieces at run time, is out of reach here.
"""

from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

from . import pck, scope, state

C_LIKE = {".ts", ".tsx", ".js", ".mjs", ".jsx", ".cs", ".c", ".h", ".cpp", ".hpp", ".cc", ".rs"}
C_LIKE |= {".java", ".kt", ".go", ".swift", ".json", ".json5", ".hx", ".zig", ".html", ".vue"}
HASH = {".gd", ".py", ".rb", ".yaml", ".yml", ".toml", ".cfg"}
OTHER = {".lua": "--", ".tscn": ";", ".tres": ";", ".godot": ";", ".rpy": "#"}
# One line of these files is one line of script.
PLAIN = {".ink", ".yarn", ".dialogue", ".po", ".csv", ".tsv", ".fountain"}
SKIP_DIRS = {"node_modules", "build", "test", "tests", "spec", "docs", "doc", "tools", "scripts"}
SKIP_DIRS |= {"prompts", "vendor", "third_party", "addons", "target", "coverage", "examples", "bench"}
PACKED_SKIP_DIRS = SKIP_DIRS - {"scripts", "prompts"}
GODOT_SOURCE = (".gd", ".tscn", ".tres", ".godot", ".cs")
MAX_FILE = pck.MAX_FILE
CHUNK = 60

# The words just before a literal that is written for developers.
DEVELOPER = re.compile(
    r"(console\.\w+|\bprint\w*|push_error|push_warning|\b(?:new|raise|throw) \w*Error|\bassert\w*|\blog\w*(\.\w+)?"
    r"|\bpanic!?|\bfaults\.(?:push|append)|\bdescribe|\bit|\btest|\bimport|\brequire|\bfrom|querySelector\w*|\bload)"
    r"\s*\(?\s*[fr]?$",
    re.IGNORECASE,
)
MACHINE = re.compile(
    r"://|[{}<>\\|]|\S=|=\S|;(?! )|^[./#@]|\w/\w+/|\.[a-z]\w{1,3}$|^\W+$|\bpx\b|\brgba?\(|^\w+\(|_\w+_|\w\.\w+\("
    r"|\bvoid main\b|\bprecision \w+p\b|\b(?:varying|uniform|attribute) \w*(?:vec|float|mat|sampler)"
)
# SVG paths, hashes and other long codes.
DRAWING = re.compile(r"[MmLl]\s?(?:-?\d|N )|(?=\w*\d)\w{20,}$|#?[0-9a-fA-F]{6,}$")
WORD = re.compile(r"[^\W\d_]+(?:['’\-][^\W\d_]+)*")


def literals(text: str, suffix: str):
    """Yield (line, words before it, value) for each string literal, skipping comments."""
    comment = OTHER.get(suffix) or ("#" if suffix in HASH else "//")
    blocks = suffix in C_LIKE
    i, line, start_of_line, size = 0, 1, 0, len(text)
    while i < size:
        c = text[i]
        if c == "\n":
            line += 1
            start_of_line = i + 1
            i += 1
        elif text.startswith(comment, i):
            # A URL inside markup isn't a comment. Strings are consumed below.
            if comment == "//" and i and text[i - 1] == ":":
                i += 2
                continue
            end = text.find("\n", i)
            i = size if end < 0 else end
        elif blocks and text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = size if end < 0 else end + 2
            line += text.count("\n", i, end)
            i = end
        elif c in "\"'`":
            if c == "'" and i and text[i - 1].isalnum():
                i += 1  # An apostrophe in markup or a Rust lifetime.
                continue
            mark = c * 3 if text.startswith(c * 3, i) and suffix in HASH | {".cs"} else c
            j = i + len(mark)
            multiline = len(mark) == 3 or c == "`"
            while j < size and not text.startswith(mark, j):
                if text[j] == "\\":
                    j += 1
                elif text[j] == "\n" and not multiline and suffix not in (".tscn", ".tres"):
                    break
                j += 1
            value = text[i + len(mark) : j]
            if j < size and text.startswith(mark, j):
                yield line, text[max(start_of_line, i - 60) : i], value, text[j + len(mark) : j + 20]
                line += value.count("\n")
                start = value.rfind("\n")
                if start >= 0:
                    start_of_line = i + len(mark) + start + 1
                i = j + len(mark)
            else:
                i += 1
        else:
            i += 1


def _clean(value: str) -> str:
    def unicode_escape(match):
        code = int(match[1] or match[2], 16)
        return chr(code) if code <= 0x10FFFF else "\ufffd"

    value = re.sub(r"\\u(?:\{([0-9a-fA-F]{1,6})\}|([0-9a-fA-F]{4}))", unicode_escape, value)
    if re.search(r"[\ud800-\udfff]", value):
        value = value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    value = re.sub(r"\\[nrt]|\s+", " ", value)
    return re.sub(r"\\(['\"`])", r"\1", value).strip()


def kind_of(value: str) -> str | None:
    """`line` for sentences and phrases, `label` for short names, None for machine text."""
    # Placeholders are part of a sentence, not a reason to skip it.
    bare = re.sub(r"\$?\{[^{}]*\}|%[-\d.]*[sdif]|</?[a-z]+[^<>]*>", " N ", value)
    if not bare or MACHINE.search(bare) or DRAWING.match(bare):
        return None
    words = [w for w in WORD.findall(bare) if w != "N"]
    if not words or len(bare) > 2000:
        return None
    if max(map(len, words)) < 3 and len(re.findall(r"\d+", bare)) >= 3:
        return None  # Coordinates.
    if any(re.search(r"[a-z][A-Z]", w) for w in words) and len(words) < 3:
        return None
    first = next((c for c in bare if c.isalpha()), "")
    ends = bare.rstrip("\"'”’)")[-1:] in ".!?…"
    if len(words) >= 3 and (first.isupper() or ends or len(words) >= 5):
        return "line"
    if len(words) >= 2 and ends:
        return "line"
    if len(words) <= 3 and first.isupper():
        return "label"
    if len(words) == 1 and ends and first.isupper() and len(words[0]) > 1:
        return "line"
    return None


def scan_text(name: str, text: str) -> list[dict]:
    suffix = PurePosixPath(name).suffix.lower()
    rows = []
    if suffix in PLAIN or suffix == ".txt":
        for number, raw in enumerate(text.splitlines(), 1):
            value = raw.strip()
            if suffix == ".po":
                match = re.match(r'(?:msgid|msgstr(?:\[\d+\])?)?\s*"(.*)"$', value)
                value = match[1] if match else ""
            value = _clean(value)
            if value and WORD.search(value) and not value.startswith(("//", "===", "---", "#")):
                rows.append({"path": name, "line": number, "kind": "line", "text": value[:1000]})
        return rows
    for number, before, raw, after in literals(text, suffix):
        if suffix in (".json", ".json5") and after.lstrip().startswith(":"):
            continue
        if DEVELOPER.search(before):
            continue
        if re.match(r"\s*\.split\((?:' '|\" \")?\)", after) and re.fullmatch(r"[a-z0-9.\-_ ]*[a-z0-9]", raw):
            continue  # A list of names in code, not a sentence being typed out word by word.
        value = _clean(raw)
        kind = kind_of(value)
        if kind:
            rows.append({"path": name, "line": number, "kind": kind, "text": value[:1000]})
    return rows


def _wanted(name: str, skip_built: bool = False, *, packed=False) -> bool:
    path = PurePosixPath(name)
    folders = {p.lower() for p in path.parts[:-1]}
    skip = PACKED_SKIP_DIRS if packed or name.lower().endswith(GODOT_SOURCE) else SKIP_DIRS
    if folders & skip or any(p.startswith(".") for p in path.parts):
        return False
    if skip_built and "dist" in folders:
        return False
    lower = path.name.lower()
    if re.search(r"(^|[._-])(test|spec|config|lock|verify|export_presets)([._-]|$)", lower) or lower in (
        "package.json",
        "build.py",
        "build.mjs",
        "build.cjs",
        "build.rs",
        "couchmix.json",
        "couchmix-dev.json",
        "tsconfig.json",
        "package-lock.json",
        "license.txt",
        "ofl.txt",
        "notices.txt",
        "readme.txt",
        "copying.txt",
        "changelog.txt",
    ):
        return False
    suffix = path.suffix.lower()
    return suffix in C_LIKE | HASH | PLAIN | set(OTHER) or (packed and suffix in (".txt", ".gdc"))


def _natural(name: str):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name)]


def _pack(name: str) -> bool:
    return name.lower().endswith(".pck") and not any(
        part.startswith(".") for part in PurePosixPath(name).parts
    )


def _godot_source(name: str) -> bool:
    return name.lower().endswith(GODOT_SOURCE) and _wanted(name, skip_built=True)


def _repo_files(repo: Path) -> list[str]:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
        names = [n for n in out.decode("utf-8", "replace").split("\0") if n]
        if not any(_pack(n) for n in names):
            # An exported cart may live under an ignored build directory. Look
            # specifically for its pack without admitting ignored source files.
            packs = subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(repo),
                    "ls-files",
                    "-z",
                    "--others",
                    "--ignored",
                    "--exclude-standard",
                    "--",
                    ":(icase)*.pck",
                ],
                stderr=subprocess.DEVNULL,
                timeout=60,
            )
            names.extend(n for n in packs.decode("utf-8", "replace").split("\0") if n)
        return names
    except (OSError, subprocess.SubprocessError):
        pass
    found = []
    for parent, folders, files in os.walk(repo):
        folders[:] = [
            f for f in folders
            if f.lower() not in PACKED_SKIP_DIRS - {"build"} and not f.startswith(".")
        ]
        found += [(Path(parent) / f).relative_to(repo).as_posix() for f in files]
    return found


def _unshipped(root: Path, names: list[str]) -> list[str]:
    """Godot projects list what they leave out of the build, such as art and sound sources."""
    patterns = []
    for name in names:
        if PurePosixPath(name).name == "export_presets.cfg":
            path = root / name
            if (
                not path.is_file()
                or not path.resolve().is_relative_to(root)
                or path.stat().st_size > MAX_FILE
            ):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            folder = PurePosixPath(name).parent
            for value in re.findall(r'^exclude_filter="([^"]*)"', text, re.MULTILINE):
                patterns += [str(folder / p.strip()) for p in value.split(",") if p.strip()]
    return patterns


def scan(source: Path) -> dict:
    """Scan a repository or a cart archive. Returns rows in file order, each phrase once per file."""
    rows, files = [], 0
    gaps = set()

    def add(name: str, data: bytes):
        nonlocal files
        if name.lower().endswith(".gdc"):
            found = []
            for line, raw in pck.strings(data, gaps):
                value = " ".join(raw.split())
                if len(value) <= 2000 and (kind := kind_of(value)):
                    found.append({"path": name, "line": line, "kind": kind, "text": value[:1000]})
        else:
            found = scan_text(name, data.decode("utf-8", "replace"))
        seen = set()
        for row in found:
            if row["text"] not in seen:
                seen.add(row["text"])
                rows.append(row)
        files += bool(found)

    def packed(name, stream):
        for path, data in pck.entries(stream, lambda n: _wanted(n, packed=True), gaps):
            add(f"{name}/{path}", data)

    if source.is_file() and source.suffix.lower() == ".pck":
        with source.open("rb") as stream:
            packed(source.name, stream)
    elif source.is_file():
        with tarfile.open(source, "r:*") as tar:
            members = [m for m in tar if m.isfile() and pck.safe_path(m.name.removeprefix("./"))]
            has_godot = any(_godot_source(m.name) for m in members)
            for member in sorted(members, key=lambda m: _natural(m.name)):
                if _pack(member.name) and not has_godot:
                    if member.size > pck.MAX_PACK:
                        gaps.add("oversized_pck")
                        continue
                    # Random seeks on a compressed tar member would re-inflate the archive.
                    with tar.extractfile(member) as src, tempfile.TemporaryFile() as stream:
                        shutil.copyfileobj(src, stream, 1 << 20)
                        stream.seek(0)
                        packed(member.name, stream)
                elif member.size <= MAX_FILE and _wanted(member.name):
                    add(member.name, tar.extractfile(member).read())
    else:
        root = source.resolve()
        names = _repo_files(root)
        unshipped = _unshipped(root, names)
        names = [
            n for n in names
            if (_pack(n) or _wanted(n))
            and not any(fnmatch.fnmatch(n, pattern) for pattern in unshipped)
            and (root / n).is_file()
            and (root / n).resolve().is_relative_to(root)
        ]
        has_source = any(_wanted(n, skip_built=True) for n in names)
        has_godot = any(_godot_source(n) for n in names)
        for name in sorted(set(names), key=_natural):
            path = root / name
            if _pack(name) and not has_godot:
                with path.open("rb") as stream:
                    packed(name, stream)
            elif _wanted(name, skip_built=has_source) and path.stat().st_size <= MAX_FILE:
                add(name, path.read_bytes())
    return {"files": files, "rows": rows, "gaps": sorted(gaps)}


KEYBOARD = (
    r"\bWASD\b|\[[A-Z]\]|\b[Pp](?:ress|RESS) (?:[A-Z]\b(?<![ABXY])|(?i:space|enter|escape|tab|shift)\b)"
    r"|(?i:\b(?:left|right)[- ]click|\bspacebar\b)"
)
FLAGS = {
    "placeholder": re.compile(r"\bTODO\b|\bFIXME\b|lorem ipsum|\bplaceholder\b|\bTBD\b|\bundefined\b", re.IGNORECASE),
    "keyboard or mouse prompt": re.compile(KEYBOARD),
}


def _check_phase(directory: Path):
    phase = state.load(directory, "campaign", {}).get("phase")
    if phase not in ("critique", "confirm", "done"):
        raise ValueError(
            "The script stays closed while play is blind. Move to the critique phase first "
            "(campaign note --phase critique)"
        )


@state.transaction
def extract(directory: Path) -> dict:
    """Write the numbered script. Lines keep their ids, read marks and sightings on a rerun."""
    state.need_current(directory)
    _check_phase(directory)
    game = state.load(directory, "campaign", {})["game"]
    source = Path(game["archive"] or game["repo"])
    found = scan(source)
    old = {(r["path"], r["text"]): r for r in state.load(directory, "script", {}).get("rows", [])}
    number = max((int(r["id"][1:]) for r in old.values()), default=0)
    rows = []
    for row in found["rows"]:
        before = old.get((row["path"], row["text"]))
        if before:
            row = {**before, "line": row["line"], "kind": row["kind"]}
        else:
            number += 1
            row = {"id": f"T{number:04}", **row, "read": False, "seen": []}
        row["flags"] = [name for name, rule in FLAGS.items() if rule.search(row["text"])]
        rows.append(row)
    script = {
        "source": str(source),
        "extracted": state.now(),
        "rows": rows,
        "gaps": found["gaps"],
        "notes": state.load(directory, "script", {}).get("notes", []),
    }
    scope.save_critique(directory, "script", script)
    _write_script(directory, script)
    return {"ok": True, "script": str(directory / "script.md"), **status(directory)}


def _write_script(directory: Path, script: dict):
    lines = ["# Script", "", f"Player-facing text found in `{script['source']}`.", ""]
    if script.get("gaps"):
        lines += ["## Extraction gaps", "", *(f"- `{gap}`" for gap in script["gaps"])]
    path = None
    for row in script["rows"]:
        if row["path"] != path:
            path = row["path"]
            lines += ["", f"## {path}", ""]
        flags = f" **[{', '.join(row['flags'])}]**" if row["flags"] else ""
        mark = "" if row["kind"] == "line" else " _(label)_"
        lines.append(f"- {row['id']} :{row['line']} {row['text']}{mark}{flags}")
    (directory / "script.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def status(directory: Path) -> dict:
    script = state.load(directory, "script", None)
    if script is None:
        return {"extracted": False}
    lines = [r for r in script["rows"] if r["kind"] == "line"]
    return {
        "extracted": True,
        "gaps": script.get("gaps", []),
        "lines": len(lines),
        "labels": len(script["rows"]) - len(lines),
        "read": sum(r["read"] for r in lines),
        "seen_in_play": sum(bool(r["seen"]) for r in lines),
        "flagged": [
            {k: r[k] for k in ("id", "text", "flags")} for r in script["rows"] if r["flags"]
        ][:40],
        "stopped": script.get("stopped"),
        **{k: script[k] for k in ("pending_path", "excluded_pending") if k in script},
    }


def _acknowledge(script: dict, note: str | None) -> None:
    """A note belongs to exactly the last batch, even when switching filters."""
    text = state.required(note, "a --note on the last batch, or --repeat to see it again")
    pending = script.pop("pending")
    script.setdefault("notes", []).append({"lines": pending, "note": text, "at": state.now()})
    wanted = set(pending)
    for row in script["rows"]:
        if row["id"] in wanted:
            row["read"] = True


@state.transaction
def read(directory: Path, *, note: str = "", path: str | None = None, repeat=False) -> dict:
    """Hand out the next unread lines in file order. Asks what the previous batch showed."""
    script = state.load(directory, "script", None)
    if script is None:
        raise ValueError("Run campaign story CAMPAIGN extract first")
    if repeat and (note or path is not None or not script.get("pending")):
        raise ValueError("Use --repeat alone when a batch is pending")
    targeted = state.load(directory, "campaign", {}).get("scope") == "targeted"
    if targeted and path is None and script.get("pending"):
        path = script.get("pending_path")
    if script.get("pending") and not repeat:
        _acknowledge(script, note)
    todo = [r for r in script["rows"] if r["kind"] == "line" and not r["read"]]
    selected = todo if path is None else [r for r in todo if r["path"].startswith(path)]
    if repeat:
        batch = [r for r in todo if r["id"] in script["pending"]]
    else:
        batch = selected[:CHUNK]
        script.pop("stopped", None)
        script.pop("excluded_pending", None)
        script.pop("pending_path", None)
        script["pending"] = [r["id"] for r in batch]
        if targeted and path is not None and batch:
            script["pending_path"] = path
        scope.save_critique(directory, "script", script)
    result = {
        "ok": True,
        "lines": [f"{r['id']} {r['path']}:{r['line']} {r['text']}" for r in batch],
        "left": len(todo) - len(batch),
        "done": not todo,
    }
    if targeted and path is not None:
        result.update(path=path, path_left=len(selected) - len(batch), path_done=not selected)
    return result


@state.transaction
def saw(directory: Path, line_id: str, session: str, frame: int) -> dict:
    """Mark a line as seen on screen in play."""
    script = state.load(directory, "script", {"rows": []})
    row = state.pick(script["rows"], line_id, "script line")
    state.live_frame(directory, session, frame)
    place = f"{state.session_name(directory, session)}:{frame}"
    if place not in row["seen"]:
        row["seen"].append(place)
    scope.save_critique(directory, "script", script)
    return {"ok": True, "line": row}


@state.transaction
def stop(
    directory: Path, reason: str, *, note: str | None = None, exclude_pending: bool = False
) -> dict:
    """End the reading before the last line. The report says how much was left and why."""
    state.need_current(directory)
    _check_phase(directory)
    script = state.load(directory, "script", None)
    if script is None:
        raise ValueError("Run campaign story CAMPAIGN extract first")
    mode = state.load(directory, "campaign", {}).get("scope")
    if mode == "full":
        raise ValueError("Read the remaining text for a full campaign or use campaign end-early")
    script["stopped"] = state.required(reason, "why the rest won't be read")
    if note is not None and exclude_pending:
        raise ValueError("Choose either --note or --exclude-pending")
    if script.get("pending"):
        if note is not None:
            _acknowledge(script, note)
        elif exclude_pending or mode != "targeted":
            # Legacy campaigns allowed a stop at any point. Keep excluded text unread.
            script["excluded_pending"] = script["pending"]
        else:
            raise ValueError(
                "Give --note for the pending batch or --exclude-pending if it is outside the target"
            )
    elif note is not None or exclude_pending:
        raise ValueError("No pending batch. Use just --reason")
    script["pending"] = []
    script.pop("pending_path", None)
    scope.save_critique(directory, "script", script)
    return {"ok": True, **status(directory)}


def missing(directory: Path) -> list[str]:
    script = state.load(directory, "script", None)
    if script is None:
        return ["Extract the game's text (campaign story CAMPAIGN extract)"]
    full = state.load(directory, "campaign", {}).get("scope") == "full"
    if script.get("stopped") and not full:
        return []
    left = sum(1 for r in script["rows"] if r["kind"] == "line" and not r["read"])
    if left:
        if full:
            return [f"Read the last {left} lines of the script (campaign story CAMPAIGN read)"]
        return [f"Read the last {left} lines of the script, or say why not (campaign story CAMPAIGN stop)"]
    return []
