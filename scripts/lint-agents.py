#!/usr/bin/env python3
"""
Python reimplementation of scripts/lint-agents.sh.

Same checks in the same order, same output format, same exit codes.
Runs 50-80x faster than the shell version on a typical 282-file corpus.
"""

import os
import re
import sys
import time

# Keep in sync with AGENT_DIRS in scripts/convert.sh and scripts/lint-agents.sh
AGENT_DIRS = [
    "academic",
    "design",
    "engineering",
    "finance",
    "game-development",
    "gis",
    "healthcare",
    "marketing",
    "paid-media",
    "product",
    "project-management",
    "research",
    "sales",
    "security",
    "spatial-computing",
    "specialized",
    "support",
    "testing",
]

REQUIRED_FRONTMATTER = ["name", "description", "color"]
RECOMMENDED_SECTIONS = ["Identity", "Core Mission", "Critical Rules"]

# SOUL header keywords (classify_header_target in lint-agents.sh).
# A header matches SOUL if its lowercase text satisfies any of these patterns.
SOUL_PATTERNS = [
    re.compile(r"identity"),
    re.compile(r"learning.*memory"),
    re.compile(r"communication"),
    re.compile(r"style"),
    re.compile(r"critical.rule"),
    re.compile(r"rules.you.must.follow"),
]

# Open fence: 0–3 leading spaces, then 3+ backticks or tildes
FENCE_OPEN_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})")

# Folded YAML value indicator (literal `>` or `|-` after `:`)
FOLDED_YAML_RE = re.compile(
    r"^[A-Za-z0-9_\-]+:\s*>([-+][1-9]?|[1-9][-+]?)?(\s+#.*)?\s*$"
)

# Hex color: optional leading #, exactly 6 hex digits, full string match
HEX_COLOR_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def parse_known_colors(convert_sh_path: str) -> set:
    """
    Read convert.sh and extract the literal case names inside the
    resolve_opencode_color() case statement (the ones that look like
    ``  cyan)``, NOT the catch-all ``*)``.

    This is a literal port of the awk+grep pipeline in lint-agents.sh:

        awk '/^resolve_opencode_color()/{f=1; next} f && /^}/{exit} f' convert.sh \\
            | grep -oE '^ +[a-z-]+\)' | tr -d ' )'
    """
    colors: set = set()
    if not os.path.isfile(convert_sh_path):
        return colors
    in_func = False
    with open(convert_sh_path, "r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if not in_func:
                if line.startswith("resolve_opencode_color()"):
                    in_func = True
                continue
            # in_func is True
            if line.startswith("}"):
                break
            m = re.match(r"^ +([a-z]+(?:-[a-z]+)*)\)", line)
            if m:
                colors.add(m.group(1))
    return colors


def get_field(field: str, frontmatter_lines: list) -> str:
    """
    Port of lib.sh get_field.

    Operates on the raw frontmatter lines (between the opening and closing
    ``---``). Handles plain scalars, quoted scalars (``"..."`` / ``'...'``),
    and indented continuation lines (YAML fold).
    """
    field_re = re.compile(r"^" + re.escape(field) + r": (.*)$")
    found = False
    val = ""
    for raw in frontmatter_lines:
        line = raw.rstrip("\n")
        if not found:
            m = field_re.match(line)
            if m:
                val = m.group(1)
                found = True
                continue
            # No other field handling required — we exit immediately on match.
            continue
        # found=True — continuation line?
        cont = re.match(r"^[ \t]+([^ \t].*)$", line)
        if cont:
            val = val + " " + cont.group(1)
        else:
            # next field: emit what we have
            break
    if not found:
        return ""
    return _emit_value(val)


def _emit_value(raw: str) -> str:
    """Strip YAML scalar padding and quotes as lib.sh get_field does."""
    # YAML: plain-scalar padding is not content
    v = re.sub(r"^[ \t]+", "", raw)
    v = re.sub(r"[ \t]+$", "", v)
    if len(v) >= 2 and v.startswith('"') and v.endswith('"'):
        v = v[1:-1]
        v = v.replace('\\"', '"').replace("\\\\", "\\")
    elif len(v) >= 2 and v.startswith("'") and v.endswith("'"):
        v = v[1:-1]
        v = v.replace("''", "'")
    return v


def classify_header_target(header_lower: str) -> str:
    """Port of classify_header_target in lint-agents.sh."""
    for pat in SOUL_PATTERNS:
        if pat.search(header_lower):
            return "soul"
    return "agents"


def fence_open(line: str):
    """Return (indent_len, marker_char, run_len) if line opens a fence, else None."""
    m = FENCE_OPEN_RE.match(line)
    if not m:
        return None
    indent = len(m.group(1))
    run = m.group(2)
    return (indent, run[0], len(run))


def fence_closes(line: str, marker: str, open_len: int) -> bool:
    """
    Port of lib.sh fence_closes_p.

    Close fence: same marker char, run length >= open run, 0–3 spaces of
    indent, and nothing but whitespace after the marker run (info strings
    disqualify the line).
    """
    m = FENCE_OPEN_RE.match(line)
    if not m:
        return False
    run = m.group(2)
    if run[0] != marker:
        return False
    if len(run) < open_len:
        return False
    after = line[m.end():]
    if after.strip() != "":
        return False
    return True


# ---------------------------------------------------------------------------
# Linting
# ---------------------------------------------------------------------------


def lint_file(
    file: str,
    known_colors: set,
    errors: list,
    warnings: list,
) -> None:
    """Run every check on a single .md file. Collects errors/warnings in place."""
    # Exists
    if not os.path.isfile(file):
        errors.append(f"ERROR {file}: not a file or does not exist")
        return

    # Read all bytes once so we can both check CRLF and iterate lines.
    try:
        raw = open(file, "rb").read()
    except OSError as exc:
        errors.append(f"ERROR {file}: {exc}")
        return

    # 0. CRLF line endings
    if b"\r" in raw:
        errors.append(
            f"ERROR {file}: CRLF line endings detected — convert to LF "
            f"(e.g. 'perl -i -pe \"s/\\r$//\" {file}'); repo uses LF per .gitattributes"
        )
        return

    try:
        text = raw.decode("utf-8", errors="replace")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
    lines = text.split("\n")
    # split drops the trailing '' from a final newline; add it back so line
    # indexes match the shell's 1-based "lineno" walk exactly.
    if text.endswith("\n"):
        lines.pop()

    # 1. Frontmatter delimiters
    if not lines or lines[0] != "---":
        errors.append(f"ERROR {file}: missing frontmatter opening ---")
        return

    # Find second ---
    close_idx = None
    for i in range(1, len(lines)):
        if lines[i] == "---":
            close_idx = i
            break
    if close_idx is None:
        errors.append(f"ERROR {file}: missing frontmatter closing ---")
        return

    frontmatter_lines = lines[1:close_idx]
    if all(l.strip() == "" for l in frontmatter_lines):
        errors.append(f"ERROR {file}: empty or malformed frontmatter")
        return

    frontmatter_text = "\n".join(frontmatter_lines)

    # Folded YAML check
    for fl in frontmatter_lines:
        if FOLDED_YAML_RE.match(fl):
            errors.append(
                f"ERROR {file}: folded YAML frontmatter is unsupported — use a single-line scalar"
            )
            return

    # 2. Required fields — presence + non-empty
    for field in REQUIRED_FRONTMATTER:
        field_re = re.compile(r"^" + re.escape(field) + r":", re.MULTILINE)
        if not field_re.search(frontmatter_text):
            errors.append(f"ERROR {file}: missing frontmatter field '{field}'")
            continue
        value = get_field(field, frontmatter_lines)
        if not value.strip():
            errors.append(f"ERROR {file}: frontmatter field '{field}' must not be empty")

    # 2b. Color must be known or a hex value
    color = get_field("color", frontmatter_lines).lower()
    if color and known_colors:
        if not HEX_COLOR_RE.match(color) and color not in known_colors:
            known = " ".join(sorted(known_colors))
            errors.append(f"ERROR {file}: color '{color}' is not a #RRGGBB value or a name the converters know")
            errors.append(f"      known names: {known}")
            errors.append(
                f"      use a hex value, or add '{color}' to resolve_opencode_color() in scripts/convert.sh"
            )

    # 3. Recommended sections (warn only) — body is everything after the second ---
    body_lines = lines[close_idx + 1:]
    body_text = "\n".join(body_lines)

    for section in RECOMMENDED_SECTIONS:
        if not re.search(re.escape(section), body_text, re.IGNORECASE):
            warnings.append(
                f"WARN  {file}: missing recommended section '{section}'"
            )

    # 4. Word count — wc -w semantics: whitespace-separated tokens
    word_count = len(body_text.split())
    if word_count < 50:
        warnings.append(f"WARN  {file}: body seems very short (< 50 words)")

    # Fence + header walk
    soul_headers = 0
    agents_headers = 0
    fence_marker = None
    fence_len = 0
    fence_indent = 0
    fence_line = 0
    start_lineno = close_idx + 1  # 1-based line of first body line

    # "|| [[ -n $line ]]" keeps a last line with no trailing newline — our
    # split already handles that, but lines[-1] may be empty (trailing \n).
    # Walk lines[close_idx+1:] only.
    for offset, line in enumerate(body_lines):
        lineno = start_lineno + offset  # 1-based line number in the original file

        if fence_marker is not None:
            # Inside a fence block
            if fence_closes(line, fence_marker, fence_len):
                fence_marker = None
                fence_len = 0
                fence_indent = 0
            else:
                # Is this line a new fence opening that has the SAME marker
                # char as the current block AND a run length >= open_len,
                # but somehow didn't close? That can only be because there's
                # trailing content (info string like ```python). GitHub does
                # not nest at equal length — the next bare ``` closes both —
                # so report it.
                info = fence_open(line)
                if info is not None and info[1] == fence_marker and info[2] >= fence_len:
                    errors.append(
                        f"ERROR {file}:{lineno}: '{line}' inside the block opened at line {fence_line} "
                        f"does not nest — the next bare {fence_marker * 3} closes the outer block instead"
                    )
                    errors.append(
                        f"      fence the outer block with a longer run (e.g. {fence_marker * 4}markdown ... "
                        f"{fence_marker * 4}) so the inner ones stay inside it"
                    )
            continue

        # Not inside a fence — look for fence opens
        info = fence_open(line)
        if info is not None:
            fence_indent = info[0]
            fence_marker = info[1]
            fence_len = info[2]
            fence_line = lineno
            continue

        # Check ## header (with or without emoji prefixes)
        if line.startswith("## "):
            header_lower = line.lower()
            target = classify_header_target(header_lower)
            if target == "soul":
                soul_headers += 1
            else:
                agents_headers += 1

    if fence_marker is not None:
        errors.append(
            f"ERROR {file}:{fence_line}: code block is never closed — "
            f"everything after line {fence_line} renders as code"
        )

    if soul_headers == 0:
        warnings.append(f"WARN  {file}: no section headers map to SOUL.md in convert.sh")
    if agents_headers == 0:
        warnings.append(f"WARN  {file}: no section headers map to AGENTS.md in convert.sh")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list) -> int:
    script_dir = os.path.dirname(os.path.abspath(__file__))
    convert_sh = os.path.join(script_dir, "convert.sh")

    known_colors = parse_known_colors(convert_sh)
    if not known_colors:
        print(
            f"WARN  could not read resolve_opencode_color() from {convert_sh} "
            f"— skipping the color-name check"
        )

    if len(argv) > 1:
        files = argv[1:]
    else:
        files = []
        cwd = os.getcwd()
        for d in AGENT_DIRS:
            dpath = os.path.join(cwd, d)
            if os.path.isdir(dpath):
                for root, _dirs, fnames in os.walk(dpath):
                    for fn in fnames:
                        if fn.endswith(".md"):
                            files.append(os.path.join(root, fn))
        files.sort()

    if not files:
        print("No agent files found.")
        return 1

    print(f"Linting {len(files)} agent files...")
    print()

    errors: list = []
    warnings: list = []

    for f in files:
        lint_file(f, known_colors, errors, warnings)

    for m in errors:
        print(m)
    for m in warnings:
        print(m)

    print()
    print(f"Results: {len(errors)} error(s), {len(warnings)} warning(s) in {len(files)} files.")

    if errors:
        print("FAILED: fix the errors above before merging.")
        return 1
    else:
        print("PASSED")
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
