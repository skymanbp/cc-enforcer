"""cc-enforcer — 圣旨 (Imperial Edicts) system.

User-defined per-project hard rules that ride on top of the built-in 12
rules. Loaded from a TOML file (project-level by default), injected into
the session-start / user-prompt soft-layer reminders, and enforced as
PreToolUse DENY when a regex matches Edit / Write content or Bash
commands.

Why TOML and not YAML:
  Python stdlib ships `tomllib` (3.11+) but no YAML parser. cc-enforcer
  has a strict no-third-party-deps contract (README, Contributing), and
  rolling a custom YAML subset is fragile. TOML's array-of-tables shape
  is verbose but unambiguous, which suits a config file users hand-edit.

File location resolution (first existing file wins; see `edicts_path`):
  1. ${CLAUDE_PROJECT_DIR}/.claude/cc-enforcer/edicts.toml — project,
     team-shareable, recommended
  2. $(cwd)/.claude/cc-enforcer/edicts.toml — only when cwd carries a
     project-root marker (v0.18.1, for the contexts where Claude Code
     does not propagate CLAUDE_PROJECT_DIR)
  3. ${HOME}/.claude/cc-enforcer/edicts.toml — personal global fallback

Schema:

    [[edicts]]
    id = "E01"
    text = "禁止使用 mongoose，统一用 prisma"
    short = "No mongoose; use prisma"  # optional per-turn form
    severity = "must"   # must (default) | should
    deny_edit = ['''from ["']mongoose["']''']  # optional, list of regexes
    deny_bash = ['''npm (i|install) mongoose''']  # optional, list of regexes
    note = "已统一到 prisma；mongoose 在 PR #142 移除"  # optional

`text` is what the agent sees in the soft-layer injection — it must be
short and imperative. `short` (optional) is a one- or two-sentence form
the per-turn reminder shows instead of `text`; the SessionStart contract
shows `text` unless the hook-output cap forces the short form (see
`render_injection`). `deny_edit` /
`deny_bash` are what the hard layer
matches; missing → soft-layer only. `severity = "should"` downgrades the
edict to soft-layer only (no DENY).

Failing-open everywhere: a malformed file, a missing file, or a broken
regex → the affected edict is skipped (with a stderr diagnostic) but no
tool call is blocked due to a bug in this loader.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from . import lang as lang_lib
from . import projroot, tomlio

_PLUGIN_NAME = projroot.PLUGIN_NAME
_EDICTS_FILENAME = "edicts.toml"
_VALID_SEVERITIES = {"must", "should"}


class Edict:
    """One parsed edict with its compiled regex patterns.

    Compiled patterns live alongside the source-string `deny_*` lists so
    diagnostics can name which pattern matched without recompiling.

    A plain `__slots__` class rather than a frozen dataclass (v0.40):
    `dataclasses` drags `inspect`, `ast`, `dis` and `tokenize` into every
    hook process for ~10 ms, and this module is imported by three of the
    four hooks on every invocation. The class keeps the dataclass surface
    the callers and tests use — keyword construction with defaults,
    equality, a readable repr — and nothing else.
    """

    __slots__ = ("id", "text", "severity", "note", "short", "deny_edit",
                 "deny_bash", "_compiled_edit", "_compiled_bash")

    def __init__(
        self, *, id: str, text: str, severity: str, note: str = "",
        short: str = "",
        deny_edit: tuple[str, ...] = (), deny_bash: tuple[str, ...] = (),
        _compiled_edit: tuple[tuple[str, re.Pattern[str]], ...] = (),
        _compiled_bash: tuple[tuple[str, re.Pattern[str]], ...] = (),
    ) -> None:
        self.id = id
        self.text = text
        self.severity = severity  # "must" | "should"
        self.note = note
        # The per-turn form of `text`; "" = none, the reminder shows `text`.
        self.short = short
        self.deny_edit = deny_edit
        self.deny_bash = deny_bash
        # Compiled regex pairs: (source, compiled). A source whose compile
        # failed is dropped here (and a diagnostic is logged).
        self._compiled_edit = _compiled_edit
        self._compiled_bash = _compiled_bash

    def _key(self) -> tuple:
        return (self.id, self.text, self.severity, self.note, self.short,
                self.deny_edit, self.deny_bash)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Edict) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __repr__(self) -> str:
        return (f"Edict(id={self.id!r}, text={self.text!r}, "
                f"severity={self.severity!r}, note={self.note!r}, "
                f"short={self.short!r}, "
                f"deny_edit={self.deny_edit!r}, deny_bash={self.deny_bash!r})")

    @property
    def is_hard(self) -> bool:
        """True if this edict can physically DENY (must + has patterns)."""
        return self.severity == "must" and (
            bool(self._compiled_edit) or bool(self._compiled_bash)
        )


# v0.30 — the project-root predicate and its cwd wrapper moved to
# `lib/projroot.py`. `sync_gate.py` carried a byte-identical copy under a
# comment saying "same heuristic as lib/edicts.py", which named the
# invariant without holding it. These aliases keep this module's own
# call sites reading the way they always did.
_looks_like_project_root = projroot.looks_like_project_root
_cwd_if_project_root = projroot.cwd_if_project_root


def edicts_path() -> Path | None:
    """Resolve the edicts.toml location to READ, or None if not found.

    Resolution order (first existing file wins):
      1. ``${CLAUDE_PROJECT_DIR}/.claude/cc-enforcer/edicts.toml``
      2. ``$(cwd)/.claude/cc-enforcer/edicts.toml`` — only when cwd has
         a project-root marker (``.git`` / ``.claude``). v0.18.1 added
         this step.
      3. ``${HOME}/.claude/cc-enforcer/edicts.toml`` — personal global.

    Rationale for the cwd fallback (v0.18.1): Claude Code's Bash tool
    does not reliably propagate ``CLAUDE_PROJECT_DIR`` to subprocesses
    on Windows, so the loader (used by hooks) and the writer (used by
    ``manage_edicts.py``) silently failed to see project-level edicts
    even when run from the project root. cwd is reliable in that
    context and `_looks_like_project_root` keeps the heuristic narrow
    enough to avoid false positives in ``~/Downloads`` etc.
    """
    candidates: list[Path] = []
    proj = os.environ.get("CLAUDE_PROJECT_DIR")
    if proj:
        candidates.append(projroot.config_file(Path(proj), _EDICTS_FILENAME))
    cwd_root = _cwd_if_project_root()
    if cwd_root is not None:
        cwd_candidate = projroot.config_file(cwd_root, _EDICTS_FILENAME)
        # Avoid duplicating step 1 if env var already pointed at cwd.
        if not candidates or candidates[0] != cwd_candidate:
            candidates.append(cwd_candidate)
    candidates.append(global_path())
    for c in candidates:
        if c.is_file():
            return c
    return None


def global_path() -> Path:
    """Personal-global edicts.toml under the user's home — single definition.

    `edicts_path()` reads it as its last candidate and `manage_edicts.py
    --global` writes to it. Before v0.33 the CLI carried its own
    `Path.home() / ".claude" / "<name>" / ...` literal with the plugin name
    inlined, so a plugin rename that updated `_PLUGIN_NAME` would have left
    `--global` WRITING to the old directory while this loader READS the new
    one — silently, both sides being failing-open.
    """
    return projroot.config_file(Path.home(), _EDICTS_FILENAME)


def default_project_path() -> Path | None:
    """The recommended location to WRITE a new project edict file.

    Resolution order:
      1. ``${CLAUDE_PROJECT_DIR}/.claude/cc-enforcer/edicts.toml``
      2. ``$(cwd)/.claude/cc-enforcer/edicts.toml`` — only when cwd
         looks like a project root (v0.18.1).
      3. ``None`` — caller must surface an error (e.g. require
         ``--global`` or set the env var). ``manage_edicts.py``
         exits 2 with an actionable diagnostic in that case.

    Same rationale as `edicts_path()` for the cwd fallback step.
    """
    proj = os.environ.get("CLAUDE_PROJECT_DIR")
    if proj:
        return projroot.config_file(Path(proj), _EDICTS_FILENAME)
    cwd_root = _cwd_if_project_root()
    if cwd_root is not None:
        return projroot.config_file(cwd_root, _EDICTS_FILENAME)
    return None


def _warn(msg: str) -> None:
    sys.stderr.write(f"[cc-enforcer edicts] {msg}\n")


def _compile_patterns(
    edict_id: str, kind: str, patterns: list[str],
) -> tuple[tuple[str, re.Pattern[str]], ...]:
    """Compile a list of regex source strings; drop the broken ones."""
    out: list[tuple[str, re.Pattern[str]]] = []
    for pat in patterns:
        try:
            out.append((pat, re.compile(pat)))
        except re.error as e:
            _warn(
                f"edict {edict_id} has invalid {kind} regex {pat!r}: {e}. "
                f"Skipping this pattern (other patterns still apply)."
            )
    return tuple(out)


def _parse_one(raw: dict) -> Edict | None:
    """Validate + compile one [[edicts]] entry. Returns None if unusable."""
    eid = raw.get("id")
    text = raw.get("text")
    if not isinstance(eid, str) or not eid.strip():
        _warn(f"skipping edict with missing / non-string id: {raw!r}")
        return None
    if not isinstance(text, str) or not text.strip():
        _warn(f"edict {eid}: missing / non-string 'text', skipping")
        return None

    severity = raw.get("severity", "must")
    # v0.25.1 — the isinstance guard is the fix, not decoration. TOML
    # happily parses `severity = ["must"]`, and `list not in set` raises
    # `TypeError: unhashable type: 'list'`. That escaped load() — whose
    # own docstring promises it never raises — and unwound through every
    # downstream check in read_guard (edicts load first on the Edit/Write
    # path) into the outer failing-open handler, switching rules 04 + 08
    # OFF for the entire session. Same defect class as the v0.25
    # UnicodeDecodeError fix: that one hardened HOW the file is read,
    # this one hardens WHAT the parsed values may be.
    if not isinstance(severity, str) or severity not in _VALID_SEVERITIES:
        _warn(
            f"edict {eid}: severity {severity!r} not in {sorted(_VALID_SEVERITIES)}; "
            f"falling back to 'must'"
        )
        severity = "must"

    note = raw.get("note", "")
    if not isinstance(note, str):
        note = str(note)

    # `short` is shown INSTEAD of `text` on some turns, so a value that is
    # not a string is dropped rather than coerced like `note`: `str(["x"])`
    # would put a Python list literal in front of the agent as the rule.
    short = raw.get("short", "")
    if not isinstance(short, str):
        _warn(f"edict {eid}: short {short!r} is not a string, ignoring it")
        short = ""

    def _coerce_pat_list(field_name: str) -> list[str]:
        v = raw.get(field_name, [])
        if v is None:
            return []
        if not isinstance(v, list):
            _warn(f"edict {eid}: {field_name} is not a list, ignoring")
            return []
        out: list[str] = []
        for item in v:
            if isinstance(item, str) and item:
                out.append(item)
            else:
                _warn(f"edict {eid}: {field_name} entry {item!r} not a non-empty string, skipping")
        return out

    edit_src = _coerce_pat_list("deny_edit")
    bash_src = _coerce_pat_list("deny_bash")

    edit_pats = _compile_patterns(eid, "deny_edit", edit_src)
    bash_pats = _compile_patterns(eid, "deny_bash", bash_src)

    return Edict(
        id=eid,
        text=text.strip(),
        severity=severity,
        note=note.strip(),
        short=short.strip(),
        deny_edit=tuple(edit_src),
        deny_bash=tuple(bash_src),
        _compiled_edit=edit_pats,
        _compiled_bash=bash_pats,
    )


def load() -> list[Edict]:
    """Load and return the list of edicts.

    Empty list when:
      • no edicts.toml exists (the normal case for projects not using
        圣旨)
      • the file is empty / has no `[[edicts]]` tables
      • tomllib unavailable (Python < 3.11 — below the floor the README
        states, so it should never happen on a supported interpreter)

    Never raises: any parse / IO error is logged to stderr and an empty
    list returned, so the surrounding hooks fall through to their usual
    behaviour.
    """
    p = edicts_path()
    if p is None:
        return []
    # Asked only once a file exists: `available()` is what imports the
    # parser, and a project with no edicts.toml — the common case — must
    # not pay for it on every hook invocation (v0.40).
    if not tomlio.available():
        return []
    # Hardened shared reader: strips a UTF-8 BOM and reports a non-UTF-8
    # file instead of letting UnicodeDecodeError escape this function —
    # which used to switch read-before-edit OFF for the whole session.
    data = tomlio.parse_toml_file(p, _warn)
    if data is None:
        return []

    raw_list = data.get("edicts", [])
    if not isinstance(raw_list, list):
        _warn(f"{p}: top-level 'edicts' must be an array of tables")
        return []

    out: list[Edict] = []
    seen_ids: set[str] = set()
    for raw in raw_list:
        if not isinstance(raw, dict):
            _warn(f"{p}: edicts entry is not a table, skipping: {raw!r}")
            continue
        ed = _parse_one(raw)
        if ed is None:
            continue
        if ed.id in seen_ids:
            _warn(f"{p}: duplicate edict id {ed.id!r}, keeping first definition")
            continue
        seen_ids.add(ed.id)
        out.append(ed)
    return out


# --------------------------------------------------------------------------- #
# Language resolution (v0.17 — multilingual rendering; skeleton-flipped v0.21).
#
# Both the soft-layer injection block and the PreToolUse deny reason are
# user-visible strings. English is the DEFAULT and skeleton language
# (matches inject_context.py). CC_ENFORCER_LANG=<code> selects a
# translation of the UI chrome (headers / footer / deny template); any
# code is accepted and passes through verbatim. If a code has no chrome
# translation registered below, render_injection / deny_reason fall back
# to English via `.get(lang, ...["en"])` — the edict *text* itself is
# free-form user content in whatever language the user wrote it.
# --------------------------------------------------------------------------- #
DEFAULT_LANG = lang_lib.DEFAULT

# One definition of "the active language" for the whole plugin
# (`lib/lang.py`, v0.40); this name is kept for the module's own call sites.
# Callers index the chrome dicts with `.get(lang, ...["en"])`, so an
# unregistered code degrades to English chrome, never a crash.
_resolved_lang = lang_lib.resolve


# Injection-block chrome strings keyed by language. English first =
# skeleton / source of truth. Keeping all strings here (rather than
# scattered inline) makes adding a language a one-table edit and makes
# translation drift visible at review time. Unregistered codes fall back
# to "en" at the call site (`.get(lang, ...["en"])`).
_INJECT_STRINGS = {
    "en": {
        "title": "## 🏛️ Imperial Edicts (project hard rules; priority > builtin 12)",
        "intro": (
            "> User-defined, hot-reloadable. `must` = physically enforced "
            "(DENY on violation); `should` = soft reminder only."
        ),
        "th_id": "ID",
        "th_sev": "Severity",
        "th_imp": "Imperative",
        "th_hard": "Hard-enforced",
        "footer": (
            "> Violating a `must` edict on Edit/Write/Bash triggers a "
            "PreToolUse DENY; the deny reason names the offending edict ID."
        ),
        "must": "🚨 **must**",
        "should": "⚠️ should",
        "ew_unit": "Edit/Write",
        "bash_unit": "Bash",
        "short_tag": "*(short)*",
        "short_file_tag": "*(short, file)*",
        "legend_contract": "*(short)* = full text in the session-start contract",
        "legend_file": (
            "*(short, file)* = full text: Read `{path}` or run "
            "`/cc-enforcer:edict list`"
        ),
        "legend_join": "; ",
    },
    "zh": {
        "title": "## 🏛️ 圣旨（项目自定义硬规则；优先级 > 通用 12 条）",
        "intro": (
            "> 用户自定义、可热更新。`must` = 物理强制（违反即 DENY）；"
            "`should` = 软提醒。"
        ),
        "th_id": "ID",
        "th_sev": "Severity",
        "th_imp": "Imperative",
        "th_hard": "Hard-enforced",
        "footer": (
            "> 违反 must 圣旨的 Edit/Write/Bash 会被 PreToolUse DENY，"
            "deny reason 会指明具体圣旨 ID。"
        ),
        "must": "🚨 **must**",
        "should": "⚠️ should",
        "ew_unit": "Edit/Write",
        "bash_unit": "Bash",
        "short_tag": "*（简写）*",
        "short_file_tag": "*（简写·文件）*",
        "legend_contract": "*（简写）* = 全文见会话开始时的契约",
        "legend_file": (
            "*（简写·文件）* = 全文请 Read `{path}` 或运行 "
            "`/cc-enforcer:edict list`"
        ),
        "legend_join": "；",
    },
}


def is_short_legend(line: str) -> bool:
    """Whether `line` is the legend `render_injection` writes under the table.

    The legend explains the short-row tags, so a clipped table must keep
    it as long as a kept row carries a tag
    (`inject_context_impl._clip_edicts`). It starts with `> ` and a tag, in
    any registered language.
    """
    return any(
        line.startswith("> " + s[key])
        for s in _INJECT_STRINGS.values()
        for key in ("short_tag", "short_file_tag")
    )


def has_short_tag(text: str) -> bool:
    """Whether `text` contains a short-row tag, in any registered language."""
    return any(
        s[key] in text
        for s in _INJECT_STRINGS.values()
        for key in ("short_tag", "short_file_tag")
    )


# --------------------------------------------------------------------------- #
# Soft-layer injection rendering.
# --------------------------------------------------------------------------- #
def render_injection(
    edicts: list[Edict], *, lang: str | None = None, chrome: bool = True,
    short_ids: frozenset[str] = frozenset(),
    in_contract: frozenset[str] = frozenset(),
) -> str:
    """Render the edicts as a compact markdown block for injection.

    Returns an empty string when there are no edicts so injection hooks
    can simply concatenate this onto their base prompt.

    `lang` defaults to whatever `CC_ENFORCER_LANG` resolves to (English
    skeleton by default; any code accepted). Pass an explicit value when
    the caller has already resolved its own language (e.g.
    inject_context.py reuses its `_resolved_lang()` result for
    consistency between the base prompt language and the edict block
    language). An unregistered code falls back to English chrome.

    `chrome=False` drops the intro and footer sentences and keeps only the
    title and the table. The per-turn reminder uses it: the semantics of
    `must` / `should` were explained by the SessionStart block, and every
    character of the per-turn injection is paid again on every prompt.
    The data rows are identical either way, so the elision boundary in
    `inject_context._clip_edicts` sees the same shape.

    `short_ids` names the edicts whose `short` form replaces `text` in
    this rendering; an id whose edict has no `short` renders its `text`.
    Every shortened row ends with a short tag, and one legend line under
    the table says where the full text of each tag's rows is — written
    once, so the edicts file path is not repeated on every row. The
    legend must be true: `in_contract` names the edicts whose full row
    the SessionStart injection delivered
    (`inject_context_impl._session_start_row_ids`); they get `short_tag`,
    explained as "in the session-start contract". Any other shortened row
    gets `short_file_tag`, explained by the edicts file `edicts_path()`
    resolves and `/cc-enforcer:edict list`. The legend names only the
    tags the table uses. The per-turn caller shortens every edict that
    has a `short`; SessionStart shortens only to stay under the
    hook-output cap (`inject_context_impl._session_start_parts`).
    """
    if not edicts:
        return ""
    s = _INJECT_STRINGS.get(_resolved_lang(lang), _INJECT_STRINGS["en"])
    lines = ["", "---", "", s["title"], ""]
    if chrome:
        lines += [s["intro"], ""]
    tags_used: set[str] = set()
    lines += [
        f"| {s['th_id']} | {s['th_sev']} | {s['th_imp']} | {s['th_hard']} |",
        "|----|----------|-----------|---------------|",
    ]
    for e in edicts:
        sev = s["must"] if e.severity == "must" else s["should"]
        hard_bits: list[str] = []
        if e._compiled_edit:
            hard_bits.append(f"{s['ew_unit']} × {len(e._compiled_edit)}")
        if e._compiled_bash:
            hard_bits.append(f"{s['bash_unit']} × {len(e._compiled_bash)}")
        hard = " · ".join(hard_bits) if hard_bits else "—"
        shortened = bool(e.short) and e.id in short_ids
        text = e.short if shortened else e.text
        # Escape pipes in the text to keep the markdown table well-formed.
        text = text.replace("|", r"\|").replace("\n", " ")
        if shortened:
            tag = "short_tag" if e.id in in_contract else "short_file_tag"
            tags_used.add(tag)
            text = f"{text} {s[tag]}"
        lines.append(f"| `{e.id}` | {sev} | {text} | {hard} |")
    lines.append("")
    if tags_used:
        clauses: list[str] = []
        if "short_tag" in tags_used:
            clauses.append(s["legend_contract"])
        if "short_file_tag" in tags_used:
            found = edicts_path()
            source = str(found) if found is not None else _EDICTS_FILENAME
            clauses.append(s["legend_file"].format(path=source))
        lines += ["> " + s["legend_join"].join(clauses), ""]
    if chrome:
        lines += [s["footer"], ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Hard-layer scanning. Used by read_guard (Edit / Write content) and
# bash_guard (Bash command).
# --------------------------------------------------------------------------- #
class EdictHit:
    """One matching edict + the specific regex that matched."""

    __slots__ = ("edict", "pattern_source", "snippet")

    def __init__(self, *, edict: Edict, pattern_source: str, snippet: str) -> None:
        self.edict = edict
        self.pattern_source = pattern_source
        self.snippet = snippet  # short, for the deny reason

    def __eq__(self, other: object) -> bool:
        return (isinstance(other, EdictHit)
                and (self.edict, self.pattern_source, self.snippet)
                == (other.edict, other.pattern_source, other.snippet))

    def __repr__(self) -> str:
        return (f"EdictHit(edict={self.edict!r}, "
                f"pattern_source={self.pattern_source!r}, "
                f"snippet={self.snippet!r})")


def _line_window(text: str, span_start: int, span_end: int) -> str:
    """Return the line containing [span_start, span_end] (no extension)."""
    line_start = text.rfind("\n", 0, span_start)
    line_start = 0 if line_start == -1 else line_start + 1
    line_end = text.find("\n", span_end)
    line_end = len(text) if line_end == -1 else line_end
    return text[line_start:line_end]


def find_edit_violation(edicts: list[Edict], content: str) -> EdictHit | None:
    """Scan Edit/Write `new_string` / `content` against every must edict.

    Returns the first hit (by edict order, then pattern order). `should`
    edicts are skipped — they ride on the soft layer only.
    """
    if not content:
        return None
    for ed in edicts:
        if ed.severity != "must":
            continue
        for src, pat in ed._compiled_edit:
            m = pat.search(content)
            if m:
                snip = _line_window(content, m.start(), m.end())
                if len(snip) > 240:
                    snip = snip[:237] + "..."
                return EdictHit(edict=ed, pattern_source=src, snippet=snip)
    return None


def find_bash_violation(edicts: list[Edict], command: str) -> EdictHit | None:
    """Scan a Bash command against every must edict's deny_bash list."""
    if not command:
        return None
    for ed in edicts:
        if ed.severity != "must":
            continue
        for src, pat in ed._compiled_bash:
            m = pat.search(command)
            if m:
                # Bash commands are usually one line; use the matched
                # span itself as snippet so the deny is precise.
                snip = command if len(command) <= 240 else command[:237] + "..."
                return EdictHit(edict=ed, pattern_source=src, snippet=snip)
    return None


_DENY_REASON_TEMPLATES = {
    # English first = skeleton / source of truth. The Chinese variant
    # keeps the literal "圣旨" term in the headline so existing
    # keyword-contract tests (and Chinese-reading users) still see the
    # original concept name. Body labels stay in English (they're field
    # names that get programmatic treatment). Unregistered codes fall
    # back to "en" at the call site (`.get(lang, ...["en"])`).
    "en": (
        "cc-enforcer · Imperial Edict {id} violation (user-defined hard rule)\n\n"
        "Edict: {text}\n"
        "{note_line}"
        "Tool: {kind}\n"
        "Target: {target}\n"
        "Matched pattern: {pattern!r}\n\n"
        "Snippet:\n{snippet}\n\n"
        "This edict is defined in {source}. It has severity = 'must',\n"
        "so the violation is physically blocked (not a soft reminder).\n\n"
        "To proceed:\n"
        "  • Comply with the edict (recommended), or\n"
        "  • Surface the conflict to the user — they may relax the\n"
        "    edict (`severity = \"should\"`) or remove it.\n"
        "  • Do NOT silently rewrite the edict or rationalize a bypass.\n"
    ),
    "zh": (
        "cc-enforcer · 圣旨 {id} violation (user-defined hard edict)\n\n"
        "Edict: {text}\n"
        "{note_line}"
        "Tool: {kind}\n"
        "Target: {target}\n"
        "Matched pattern: {pattern!r}\n\n"
        "Snippet:\n{snippet}\n\n"
        "This edict is defined in {source}. It has severity = 'must',\n"
        "which means the violation is physically blocked (not a soft\n"
        "reminder).\n\n"
        "To proceed:\n"
        "  • Comply with the edict (recommended), or\n"
        "  • Surface the conflict to the user — they may want to relax\n"
        "    the edict (`severity = \"should\"`) or remove it.\n"
        "  • Do NOT silently rewrite the edict or rationalize a bypass.\n"
    ),
}


def deny_reason(
    hit: EdictHit, *, kind: str, tool_or_cmd: str, lang: str | None = None,
) -> str:
    """Build the cc-enforcer-style deny reason for an edict hit.

    kind: "Edit" / "Write" / "Bash" — used in the headline.
    tool_or_cmd: file_path for Edit/Write, command for Bash.
    lang: optional override; defaults to CC_ENFORCER_LANG env var
    (English skeleton by default; any code accepted, unregistered codes
    fall back to English). v0.17 — Chinese still says "圣旨" in the
    headline (the canonical Chinese term, preserves keyword-contract
    tests); English says "Imperial Edict".
    """
    ed = hit.edict
    note_line = f"Note: {ed.note}\n" if ed.note else ""
    tmpl = _DENY_REASON_TEMPLATES.get(_resolved_lang(lang), _DENY_REASON_TEMPLATES["en"])
    # The file the hit was loaded from: `load()` reads exactly the one
    # `edicts_path()` resolves, so the same resolver names it here. It may
    # be the personal global file, which "project-level" would misstate.
    source = edicts_path()
    return tmpl.format(
        source=source if source is not None else "edicts.toml",
        id=ed.id,
        text=ed.text,
        note_line=note_line,
        kind=kind,
        target=tool_or_cmd,
        pattern=hit.pattern_source,
        snippet=hit.snippet,
    )
