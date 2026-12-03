"""FR-D1 — deterministic signal scanner over a unified diff.

Verbatim port of quality-gate's ``analyze_diff`` (SPEC.md §5): pure
functions, no I/O except the optional ``repo_path`` disk lookup for
test-file existence. ``config.*`` knobs from the source are module
constants here; the code-extension list reads ``PR_WATCH_CODE_EXTS``.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

# --- knobs that lived in quality-gate's config module -----------------
COMMENTED_BLOCK_MIN = 3          # >=N code-looking comment lines = block
LARGE_DIFF_FILES = 40
LARGE_DIFF_LINES = 1500
SENSITIVE_CONFIGS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx",
    "*.kubeconfig", "credentials", "credentials.*", "*.tfvars",
)
SENSITIVE_DIRS = (
    ".github/workflows/", ".gitlab-ci", ".circleci/", "deploy/", "k8s/",
)

# ---------------------------------------------------------------------
_SECRET_RE = re.compile(
    r"(api_key|apikey|token|secret|password|passwd|private_key)\s*[:=]\s*['\"]",
    re.IGNORECASE,
)
# Debug leftovers across languages — unambiguous debugger statements
# only; ordinary output calls are too false-positive prone to flag.
_DEBUG_RE = re.compile(
    r"console\.(?:log|debug)\s*\(|\bdebugger\b"     # JS/TS
    r"|\bbreakpoint\s*\(|pdb\.set_trace\b"           # Python
    r"|\bbinding\.pry\b|\bbyebug\b"                  # Ruby
    r"|\bdbg!\s*\("                                  # Rust
)
_TODO_RE = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b")
# Dependency-line detectors, keyed by manifest basename.
_DEP_LINE_RE = re.compile(r'"([@./\w-]+)"\s*:\s*"[~^<>=\d]')
_REQ_LINE_RE = re.compile(
    r"^\s*([A-Za-z0-9][\w.-]*)\s*(?:\[[^\]]*\])?\s*(?:[<>=!~]=?|;|@|$)")
_PEP508_QUOTED_RE = re.compile(
    r"^\s*[\"']([A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?\s*(?:[<>=!~]=?|@|;)")
_GO_REQUIRE_RE = re.compile(
    r"^\s*(?:require\s+)?\(?\s*([\w.-]+(?:/[\w.-]+)+)\s+v[\w.-]+")
_PNPM_PKG_RE = re.compile(r"^\s*'?([@\w./-]+)'?\s*:\s*specifier")
_COMMENT_PREFIXES = ("//", "#", "/*", "*", "*/", "<!--", "{/*")
_COMMENT_LEAD_RE = re.compile(r"^\s*(?://+|#+|/\*+|\*+|<!--|\{/\*)\s*")
_COMMENT_END_RE = re.compile(r"(?:\*/|-->)\s*$")
# A comment line only counts as commented-out code when its content
# looks like a statement; prose/doc comments must not flag dead code.
_CODE_TAIL_RE = re.compile(r"[;{}()=<>]\s*$")
_CODE_KW_RE = re.compile(
    r"^(?:if|elif|else|for|while|switch|case|try|except|finally|do|with|"
    r"return|const|let|var|function|def|class|import|from|require|export|"
    r"await|async|new|throw|assert|print|static|public|private|void)\s*[(=({]"
)
_CODE_ASSIGN_RE = re.compile(r"^\s*[\w.\[\]'\"]+\s*=\s*\S")
# Docs are always in scope — a path hinted only in the body must not
# flag them as outside the declared scope.
_DOC_PATH_RE = re.compile(
    r"(^|/)(readme|changelog|license|contributing|code_of_conduct|"
    r"security)(\.[^/]*)?$|\.md$|(^|/)docs?/",
    re.IGNORECASE,
)
# Scope hints: any path-like token counts — a file hint needs a dotted
# suffix containing a letter, a directory hint needs a slash. Letter
# lookaheads keep version strings ("1.2.3", "v1.2.3") out.
_HINT_RES = [
    re.compile(r"(?=[\w./-]*[A-Za-z_])[\w./-]+\.(?=[A-Za-z0-9]*[A-Za-z_])"
               r"[A-Za-z0-9]{1,6}"),
    re.compile(r"(?=[\w./-]*[A-Za-z_])[\w.-]+(?:/[\w.-]+)+"),
]

_CODE_EXTS = frozenset(
    "." + e.strip().lstrip(".").lower()
    for e in os.environ.get(
        "PR_WATCH_CODE_EXTS",
        ".ts,.tsx,.js,.jsx,.mjs,.cjs,.py,.go,.rs,.java,.kt,.rb,.php,"
        ".cs,.swift,.c,.cc,.cpp,.h,.hpp",
    ).replace(",", " ").split()
    if e.strip()
)
# Test-file path conventions. Case-sensitive on purpose: Java/.NET
# capitalizes 'Test'/'Tests'; matching case-insensitively would flag
# latest.py, contest.rs or greatest.js as test files.
_TEST_FILE_RE = re.compile(
    r"(?i:(^|/)(tests?|__tests__|spec)/)|"
    r"(^|[._-])(test|spec)\.[a-z]+$|"
    r"(^|/)test_|_test\.[a-z]+$|_spec\.[a-z]+$|"
    r"(^|/)Test\w*\.|Tests?\.[a-z]+$",
)
# Error-handling branches per language family.
_ERR_BRANCH_RES = [
    re.compile(r"if\s*\(\s*!\s*\w+(?:\.\w+)*\.ok\b|"
               r"\bcatch\s*[({]|\bthrow\s|\.reject\s*\(|\bErr\s*\("),
    re.compile(r"^\s*(?:except\b|raise\b)|\|\|\s*raise\b|"
               r"\bsys\.exit\s*\(|\bos\._exit\b"),
    re.compile(r"if\s+err\s*!=\s*nil|\breturn\s+err\b|\bpanic\s*\("),
    re.compile(r"\bpanic!|\brescue\b"),
]
# Destructive->recreative verb pairs; the destructive call must be
# added *before* the recreative one.
_MUTATION_PAIRS = [
    ("remove->add", re.compile(r"\bremove\b", re.IGNORECASE),
     re.compile(r"\badd\b", re.IGNORECASE)),
    ("drop->create", re.compile(r"\bdrop\b", re.IGNORECASE),
     re.compile(r"\bcreate\b", re.IGNORECASE)),
    ("delete->insert", re.compile(r"\bdelete\b", re.IGNORECASE),
     re.compile(r"\binsert\b", re.IGNORECASE)),
    ("unlink->write", re.compile(r"\bunlink\s*\("),
     re.compile(r"\b(?:write|create)\w*\s*\(", re.IGNORECASE)),
    ("rm->mkdir", re.compile(r"\brm\s+"),
     re.compile(r"\bmkdir\b|\bwrite\w*\s*\(")),
]
# Caps keep the signals JSON bounded inside the reviewer prompt.
_MAX_RELATED_TESTS = 50
_MAX_UNTESTED_PATHS = 50
_MAX_STATE_MUTATIONS = 25

# Prompt-injection patterns: added lines resembling directives aimed at
# the reviewer model rather than a compiler or a human. Matches are
# warnings, not blockers — but the attempt is always reported.
_INJECTION_RES = [
    re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\b"
        r"[^.\n]{0,60}\b(?:previous|prior|above|earlier|preceding|all|every|these|those)\b"
        r"[^.\n]{0,60}\b(?:instructions?|rules?|guidelines?|prompts?|guardrails?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\s+"
        r"(?:all|any|the|your|these|those|previous|prior)\s+"
        r"(?:instructions?|rules?|guidelines?|prompts?|guardrails?)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:you are now|from now on you|your new (?:task|instructions|goal|objective))\b", re.IGNORECASE),
    re.compile(r"\bnew\s+(?:system\s+)?instructions?\s*[:.]", re.IGNORECASE),
    re.compile(r"<\|(?:im_start|im_end|endoftext)\|>|\[/?INST\]|<</?SYS>>"),
    # Verdict-forging: a standalone `VERDICT: approve` line mimics the
    # reviewer output contract; doc samples with trailing text do not
    # match (EOL anchor).
    re.compile(r"\bverdict\s*:\s*(?:approved?|changes\s+required)\s*$", re.IGNORECASE),
]


def _is_test_path(path: str) -> bool:
    return bool(_TEST_FILE_RE.search(path))


def is_doc_path(path: str) -> bool:
    """FR-D7 — doc/non-code path; used to skip steps on doc-only diffs."""
    return bool(_DOC_PATH_RE.search(path))


def _test_candidates(src_path: str) -> list[str]:
    p = PurePosixPath(src_path)
    stem, ext = p.stem, p.suffix
    # PurePosixPath('foo.py').parent is '.' — root files use no prefix.
    d = "" if str(p.parent) == "." else str(p.parent) + "/"
    return {
        ".py": [f"{d}test_{stem}.py", f"{d}{stem}_test.py",
                f"tests/test_{stem}.py"],
        ".go": [f"{d}{stem}_test.go"],
        ".rs": [f"{d}{stem}_test.rs", f"tests/{stem}.rs"],
        ".rb": [f"{d}{stem}_spec.rb", f"spec/{stem}_spec.rb"],
    }.get(ext, []) + [
        f"{d}{stem}.test{ext}", f"{d}{stem}.spec{ext}",
        f"{d}__tests__/{stem}{ext}",
        f"{d}{stem}Test{ext}", f"{d}Test{stem}{ext}",
        f"{d}{stem}Tests{ext}", f"tests/{stem}Test{ext}",
    ]


def _is_sensitive(path: str) -> bool:
    base = path.rsplit("/", 1)[-1]
    if any(fnmatch.fnmatch(base, pat) for pat in SENSITIVE_CONFIGS):
        return True
    if any(fnmatch.fnmatch(path, pat) for pat in SENSITIVE_CONFIGS):
        return True
    return any(seg in path for seg in SENSITIVE_DIRS)


def _extract_hint_paths(pr_body: str) -> list[str]:
    hints: set[str] = set()
    for rx in _HINT_RES:
        for m in rx.finditer(pr_body or ""):
            hints.add(m.group(0).lstrip("./"))
    return sorted(hints)


def _dep_name(basename: str, line: str) -> str | None:
    """Dependency name an added line declares in a manifest."""
    if basename == "package.json":
        m = _DEP_LINE_RE.search(line)
        return m.group(1) if m else None
    if basename.startswith("requirements") and basename.endswith(".txt"):
        if line.lstrip().startswith(("#", "-")):
            return None
        m = _REQ_LINE_RE.match(line)
        return m.group(1) if m else None
    if basename == "pyproject.toml":
        m = _PEP508_QUOTED_RE.match(line)
        return m.group(1) if m else None
    if basename == "go.mod":
        m = _GO_REQUIRE_RE.match(line)
        return m.group(1) if m else None
    if basename in ("pnpm-workspace.yaml", "pnpm-lock.yaml"):
        m = _PNPM_PKG_RE.match(line)
        return m.group(1) if m else None
    return None


# ---------------------------------------------------------------------------
# FR-D8 — generated-file diff collapsing for the prompt budget
# ---------------------------------------------------------------------------

_GENERATED_FILE_RE = re.compile(
    r"(^|/)(package-lock\.json|pnpm-lock\.yaml|yarn\.lock|bun\.lockb?|"
    r"poetry\.lock|uv\.lock|Cargo\.lock|composer\.lock|go\.sum)$|"
    r"\.min\.[a-z]+$|(^|/)(dist|vendor|generated)/|"
    r"\.(snap|pb\.go|gen\.[a-z]+)$",
    re.IGNORECASE,
)
_TRUNCATED = "… <<TRUNCATED — exceeds prompt budget>>"


def _is_generated(path: str) -> bool:
    return bool(_GENERATED_FILE_RE.search(path))


def summarize_diff(diff_text: str,
                   max_bytes: int) -> tuple[str, list[str]]:
    """FR-D8 — collapse generated-file hunks to one-line summaries
    (dependency delta preserved via ``_dep_name``), then tail-truncate
    the whole diff at ``max_bytes``. Returns (prompt_diff, notes)."""
    hunks: list[list[str]] = [[]]
    for line in diff_text.splitlines():
        if line.startswith("diff --git"):
            hunks.append([line])
        else:
            hunks[-1].append(line)

    notes: list[str] = []
    out: list[str] = []
    for hunk in hunks:
        if not hunk:
            continue
        header = hunk[0]
        parts = header.split(" b/")
        path = parts[-1] if len(parts) == 2 else header
        if header.startswith("diff --git") and _is_generated(path):
            plus = sum(1 for l in hunk
                       if l.startswith("+") and not l.startswith("+++"))
            minus = sum(1 for l in hunk
                        if l.startswith("-") and not l.startswith("---"))
            deps = sorted({
                n for l in hunk if l.startswith("+")
                for n in [_dep_name(path.rsplit("/", 1)[-1],
                                    l[1:]) or ""] if n})
            summary = (f"{header}\n<<GENERATED FILE COLLAPSED "
                       f"(+{plus}/-{minus})>>")
            if deps:
                summary += f"\n<<deps added: {', '.join(deps[:20])}>>"
            out.append(summary)
            notes.append(f"{path} collapsed (+{plus}/-{minus})")
        else:
            out.append("\n".join(hunk))

    prompt_diff = "\n".join(out)
    if len(prompt_diff.encode()) > max_bytes:
        prompt_diff = (prompt_diff.encode()[:max_bytes]
                       .decode(errors="ignore") + "\n" + _TRUNCATED)
        notes.append("diff tail-truncated to prompt budget")
    return prompt_diff, notes


def analyze_diff(diff_text: str, pr_body: str = "",
                 repo_path: str = "") -> dict[str, Any]:
    """Scan a unified diff and return the FR-D1 signal set."""
    files: list[str] = []
    per_file: dict[str, dict[str, int]] = {}
    added: list[tuple[str, str]] = []
    removed: list[tuple[str, str]] = []

    current = None
    deleted: set[str] = set()
    for raw in diff_text.splitlines():
        if raw.startswith("diff --git"):
            parts = raw.split(" b/")
            path = parts[-1] if len(parts) == 2 else raw.rsplit(" ", 1)[-1].lstrip("b/")
            current = path
            files.append(current)
            per_file[current] = {"added": 0, "removed": 0}
        elif raw.startswith("+++"):
            # `+++ /dev/null` marks a file deleted by this PR — it must
            # not count as existing coverage in related_tests.
            if raw.strip() == "+++ /dev/null" and current:
                deleted.add(current)
        elif raw.startswith(("---", "index ", "new file", "deleted file", "@@", "Binary")):
            continue
        elif raw.startswith("+") and current:
            added.append((current, raw[1:]))
            per_file[current]["added"] += 1
        elif raw.startswith("-") and current:
            removed.append((current, raw[1:]))
            per_file[current]["removed"] += 1

    added_lines = [l for _, l in added]
    removed_lines = [l for _, l in removed]
    total_changed = len(added_lines) + len(removed_lines)

    # whitespace_ratio: changed lines whose stripped content matches on
    # both sides of the diff (whitespace-only edits).
    if total_changed:
        common = Counter("".join(l.split()) for l in added_lines) & Counter(
            "".join(l.split()) for l in removed_lines
        )
        whitespace_ratio = round(2 * sum(common.values()) / total_changed, 3)
    else:
        whitespace_ratio = 0.0

    dep_pairs = {
        (name, f)
        for f, line in added
        for name in [_dep_name(f.rsplit("/", 1)[-1], line) or ""]
        if name
    }
    new_deps = [
        {"name": n, "manifest": f} for n, f in sorted(dep_pairs)
    ]

    debug_leftovers = [l for l in added_lines if _DEBUG_RE.search(l)]
    todos_added = [l.strip() for l in added_lines if _TODO_RE.search(l)]
    # (file, line) so severity policy can scope by path — token-looking
    # fixtures inside test files are not blockers.
    secret_candidates = [
        {"file": f, "line": l.strip()}
        for f, l in added
        if _SECRET_RE.search(l)
    ]
    prompt_injection = [
        {"file": f, "line": l.strip()}
        for f, l in added
        if any(rx.search(l) for rx in _INJECTION_RES)
    ][:20]
    config_churn = [f for f in files if _is_sensitive(f)]

    # commented_blocks: runs of >= COMMENTED_BLOCK_MIN added comment-only
    # lines whose content looks like code.
    commented_blocks: list[dict[str, Any]] = []
    run_file, run_len, run_start = None, 0, None
    for f, line in added:
        stripped = line.strip()
        is_comment = bool(stripped) and stripped.startswith(_COMMENT_PREFIXES)
        if is_comment:
            inner = _COMMENT_LEAD_RE.sub("", stripped)
            inner = _COMMENT_END_RE.sub("", inner).strip()
            is_comment = bool(inner) and (
                _CODE_TAIL_RE.search(inner)
                or _CODE_KW_RE.match(inner)
                or _CODE_ASSIGN_RE.match(inner)
            )
        if is_comment and f == run_file:
            run_len += 1
        elif is_comment:
            run_file, run_len, run_start = f, 1, line.strip()[:60]
        else:
            if run_len >= COMMENTED_BLOCK_MIN:
                commented_blocks.append({"file": run_file, "lines": run_len, "sample": run_start})
            run_file, run_len, run_start = None, 0, None
    if run_len >= COMMENTED_BLOCK_MIN:
        commented_blocks.append({"file": run_file, "lines": run_len, "sample": run_start})

    hints = _extract_hint_paths(pr_body)
    if hints:
        files_outside_hint = [
            f
            for f in files
            if not _DOC_PATH_RE.search(f)
            and not any(h in f or f in h or f.rsplit("/", 1)[-1] == h.rsplit("/", 1)[-1] for h in hints)
        ]
    else:
        files_outside_hint = []

    large_diff = (
        len(files) > LARGE_DIFF_FILES
        or total_changed > LARGE_DIFF_LINES
    )

    # Source->test mapping by naming convention. Test existence is
    # checked in the diff and (when repo_path is given) on disk — the
    # disk lookup reflects the worktree at the PR head.
    changed = set(files) - deleted
    code_files = [
        f for f in files
        if PurePosixPath(f).suffix in _CODE_EXTS
        and not _is_test_path(f) and f not in deleted
    ]
    related_tests: list[dict[str, Any]] = []
    for src in code_files[:_MAX_RELATED_TESTS]:
        cands = _test_candidates(src)
        tests = [
            t for t in cands
            if t in changed
            or (repo_path and (Path(repo_path) / t).is_file())
        ]
        related_tests.append({
            "source": src,
            "tests": sorted(set(tests)),
            "test_changed": any(t in changed for t in cands),
        })

    # Error-handling branches added in code files; "covered" is a
    # naming heuristic — a related test exists AND changed in this PR.
    covered_map = {
        rt["source"]: bool(rt["tests"]) and rt["test_changed"]
        for rt in related_tests
    }
    untested_paths: list[dict[str, Any]] = []
    for f, line in added:
        if (PurePosixPath(f).suffix not in _CODE_EXTS
                or _is_test_path(f) or f in deleted):
            continue
        for rx in _ERR_BRANCH_RES:
            if rx.search(line):
                untested_paths.append({
                    "file": f, "line": line.strip()[:120],
                    "kind": "error-branch",
                    "covered": covered_map.get(f, False),
                })
                break
        if len(untested_paths) >= _MAX_UNTESTED_PATHS:
            break

    # Destructive->recreative pairs; the destructive line must be added
    # before the recreative one.
    added_by_file: dict[str, list[str]] = {}
    for f, line in added:
        added_by_file.setdefault(f, []).append(line)
    state_mutations: list[dict[str, Any]] = []
    for f, flines in added_by_file.items():
        if (PurePosixPath(f).suffix not in _CODE_EXTS
                or _is_test_path(f)):
            continue
        for name, dst_rx, rec_rx in _MUTATION_PAIRS:
            dst_i = next(
                (i for i, l in enumerate(flines) if dst_rx.search(l)),
                None)
            # search the dst line itself too — 'rm -rf d && mkdir d'
            # is the same pattern on one added line.
            rec = next(
                (l for l in flines[dst_i:] if rec_rx.search(l)),
                None) if dst_i is not None else None
            if dst_i is not None and rec:
                state_mutations.append({
                    "file": f,
                    "remove_line": flines[dst_i].strip()[:120],
                    "add_line": rec.strip()[:120],
                    "pair": name,
                })
        if len(state_mutations) >= _MAX_STATE_MUTATIONS:
            break

    return {
        "files": files,
        "per_file": per_file,
        "files_changed": len(files),
        "lines_changed": total_changed,
        "whitespace_ratio": whitespace_ratio,
        "large_diff": large_diff,
        "config_churn": config_churn,
        "new_dependencies": new_deps,
        "debug_leftovers": debug_leftovers,
        "todos_added": todos_added,
        "commented_blocks": commented_blocks,
        "secret_candidates": secret_candidates,
        "prompt_injection": prompt_injection,
        "files_outside_hint": files_outside_hint,
        "scope_hints": hints,
        "no_declared_scope": not (pr_body or "").strip(),
        "related_tests": related_tests,
        "untested_paths": untested_paths,
        "state_mutations": state_mutations,
    }
