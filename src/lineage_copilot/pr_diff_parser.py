"""Unified-diff parsing/applying and dbt Jinja rendering for `pr-impact`.

A PR diff only carries changed lines, but column-level lineage needs the
whole model SQL. So we read the current file from the checkout, apply the
hunks to get the PR version, and render the dbt Jinja of both versions
(`ref`, `source`, `{% for %}` ...) into plain SQL that sqlglot can trace.

The diff is untrusted input (it may be pasted from anywhere):
- hunks are consumed by their `@@` line counts, so trailing blank lines,
  format-patch signatures or SQL `-- comments` are never misread as headers;
- Jinja runs in a sandbox with only stub dbt macros, no `range`/`lipsum`,
  capped `*`/`**`/output size and (on the main thread) a wall-clock limit;
- nothing from the diff is executed or written to disk.
"""

from __future__ import annotations

import re
import signal
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field

from jinja2.sandbox import SandboxedEnvironment

from .dbt_artifacts_loader import DbtProject, TableInfo

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_GIT_HEADER = re.compile(r"^diff --git a/(.+) b/(.+)$")
MAX_DIFF_BYTES = 2_000_000
MAX_SQL_CHARS = 200_000  # rendered model SQL; real dbt models are far smaller
RENDER_SECONDS = 3


class PatchError(ValueError):
    """The diff is malformed, does not apply, or a model cannot be rendered."""


@dataclass
class Hunk:
    old_start: int
    old_len: int
    lines: list[str] = field(default_factory=list)  # each starts with ' ', '-' or '+'


@dataclass
class FilePatch:
    old_path: str | None  # None for a new file
    new_path: str | None  # None for a deleted file
    hunks: list[Hunk] = field(default_factory=list)

    @property
    def path(self) -> str:
        return self.new_path or self.old_path or ""


def _strip_prefix(raw: str) -> str | None:
    path = raw.split("\t", 1)[0].strip()
    if path == "/dev/null":
        return None
    return path[2:] if path[:2] in ("a/", "b/") else path


def _read_hunk(lines: list[str], i: int, m: re.Match) -> tuple[Hunk, int]:
    """Consume exactly the old/new line counts announced by the `@@` header."""
    old_len = int(m.group(2)) if m.group(2) is not None else 1
    new_len = int(m.group(4)) if m.group(4) is not None else 1
    hunk = Hunk(int(m.group(1)), old_len)
    old_left, new_left = old_len, new_len
    while (old_left > 0 or new_left > 0) and i < len(lines):
        line = lines[i]
        i += 1
        if line.startswith("\\"):  # "\ No newline at end of file"
            continue
        tag = line[:1] or " "  # some tools strip the space of empty context lines
        if tag not in " -+":
            raise PatchError(f"malformed hunk line {i}: expected ' ', '-' or '+'")
        hunk.lines.append(tag + line[1:])
        old_left -= tag in " -"
        new_left -= tag in " +"
    if old_left > 0 or new_left > 0:
        raise PatchError("truncated hunk: fewer lines than its @@ header announces")
    return hunk, i


def parse_unified_diff(text: str) -> list[FilePatch]:
    if len(text) > MAX_DIFF_BYTES:
        raise PatchError(f"diff larger than {MAX_DIFF_BYTES // 1_000_000} MB")
    patches: list[FilePatch] = []
    current: FilePatch | None = None
    git_pending = False  # a `diff --git` header whose ---/+++ lines have not been seen yet
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        git = _GIT_HEADER.match(line)
        if git:  # git header: also covers pure renames that carry no ---/+++ lines
            current, git_pending = FilePatch(git.group(1), git.group(2)), True
            patches.append(current)
        elif git_pending and line.startswith("rename from "):
            current.old_path = line[len("rename from "):].strip()
        elif git_pending and line.startswith("rename to "):
            current.new_path = line[len("rename to "):].strip()
        elif line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            old, new = _strip_prefix(line[4:]), _strip_prefix(lines[i + 1][4:])
            if git_pending:  # belongs to the git header; /dev/null marks an added/deleted file
                current.old_path, current.new_path = old, new
            else:
                current = FilePatch(old, new)
                patches.append(current)
            git_pending = False
            i += 2
            continue
        elif (m := _HUNK.match(line)) and current is not None:
            git_pending = False
            hunk, i = _read_hunk(lines, i + 1, m)
            current.hunks.append(hunk)
            continue
        i += 1
    if not patches:
        raise PatchError("no file changes found — expected a unified diff (git diff / diff -u)")
    return patches


def apply_patch(old_text: str, patch: FilePatch) -> str:
    """Apply hunks to `old_text`, verifying every context/removed line."""
    old = old_text.splitlines()
    out: list[str] = []
    pos = 0  # index into `old`
    for hunk in patch.hunks:
        # `@@ -N,0` (pure insertion, e.g. git diff -U0) inserts AFTER line N
        start = hunk.old_start if hunk.old_len == 0 else max(hunk.old_start - 1, 0)
        if start < pos:
            raise PatchError(f"{patch.path}: overlapping hunks")
        out.extend(old[pos:start])
        pos = start
        for line in hunk.lines:
            tag, body = line[0], line[1:]
            if tag in (" ", "-"):
                if pos >= len(old) or old[pos].rstrip() != body.rstrip():
                    raise PatchError(f"{patch.path}: hunk does not match the checkout at line {pos + 1}")
                pos += 1
                if tag == " ":
                    out.append(body)
            else:
                out.append(body)
    out.extend(old[pos:])
    return "\n".join(out) + "\n"


class _BoundedSandbox(SandboxedEnvironment):
    """Sandbox that also refuses huge `*` / `**` results (memory/CPU bombs)."""

    intercepted_binops = frozenset(["*", "**"])

    def call_binop(self, context, operator, left, right):
        if operator == "**" and isinstance(right, (int, float)) and abs(right) > 64:
            raise PatchError("exponent too large in dbt Jinja")
        if operator == "*" and any(isinstance(x, int) and x > 10_000 for x in (left, right)):
            raise PatchError("repetition too large in dbt Jinja")
        return super().call_binop(context, operator, left, right)


@contextmanager
def _time_limit(seconds: int):
    """Wall-clock limit via SIGALRM — only possible on the main thread (CLI); no-op elsewhere."""
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "SIGALRM"):
        yield
        return

    def _expired(*_):
        raise PatchError(f"dbt Jinja took longer than {seconds}s to render")

    previous = signal.signal(signal.SIGALRM, _expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def render_dbt_sql(raw_sql: str, project: DbtProject, table: TableInfo | None = None) -> str:
    """Render dbt Jinja with stub macros: ref/source/this resolve to warehouse relations."""
    def relation(name: str) -> str:
        found = project.table_by_name(name)
        if found is None:
            return name  # unknown model: lineage for it will come back unresolved
        return ".".join(f'"{part}"' for part in found.relation if part)

    env = _BoundedSandbox()
    for unsafe in ("range", "lipsum", "cycler", "joiner"):
        env.globals.pop(unsafe, None)
    stubs = {
        "ref": lambda *args, **_: relation(str(args[-1])),
        "source": lambda source, table_name: relation(f"{source}.{table_name}"),
        "this": relation(table.name) if table else "",
        "config": lambda *_, **__: "",
        "var": lambda _name, default="NULL": default,
        "is_incremental": lambda: False,
        "env_var": lambda _name, default="": default,
    }
    try:
        with _time_limit(RENDER_SECONDS):
            out, size = [], 0
            for chunk in env.from_string(raw_sql).generate(**stubs):
                size += len(chunk)
                if size > MAX_SQL_CHARS:
                    raise PatchError(f"rendered SQL larger than {MAX_SQL_CHARS} chars")
                out.append(chunk)
            return "".join(out)
    except PatchError:
        raise
    except Exception as exc:  # noqa: BLE001 - any template/runtime error is a per-file problem
        raise PatchError(f"could not render dbt Jinja ({type(exc).__name__}: {str(exc)[:120]})") from exc
