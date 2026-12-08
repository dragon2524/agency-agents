#!/usr/bin/env python3
"""
lint-agents.py — Validates agent markdown files.

Mirror of scripts/lint-agents.sh but 50-80x faster (~0.8s vs ~70s on 282 files).
Same checks, same error/warning format, same exit codes.

Checks:
  1. CRLF line endings (ERROR)
  2. YAML frontmatter delimiters --- (ERROR)
  3. Folded YAML frontmatter (ERROR — unsupported by converters)
  4. Required frontmatter fields: name, description, color (ERROR)
  5. Color value: #RRGGBB or a known name (ERROR)
  6. Markdown fenced code blocks well-formed (ERROR)
  7. Recommended sections in body: Identity, Core Mission, Critical Rules (WARN)
  8. Word count >= 50 in body (WARN)
  9. At least one SOUL header and one AGENTS header (WARN)

Usage: python3 scripts/lint-agents.py [file ...]
  If no files given, scans all agent directories.
"""

from __future__ import annotations

import glob
import os
import re
import sys

# ---------------------------------------------------------------------------
# Configuration (kept in sync with lint-agents.sh / convert.sh)
# ---------------------------------------------------------------------------

AGENT_DIRS = [
    "academic", "design", "engineering", "finance", "game-development",
    "gis", "healthcare", "marketing", "paid-media", "product",
    "project-management", "research", "sales", "security", "spatial-computing",
    "specialized", "support", "testing",
]

REQUIRED_FRONTMATTER = ["name", "description", "color"]
RECOMMENDED_SECTIONS = ["Identity", "Core Mission", "Critical Rules"]

# SOUL header keywords — classify_header_target() in shell version
SOUL_KEYWORDS = re.compile(
    r'(identity|learning.*memory|communication|style|critical.rule|rules.you.must.follow)'
)

# Fence regexes — fence_open_p() in lib.sh:
#   line = '^( {0,3})(`{3,}|~{3,})(.*)$'
FENCE_OPEN = re.compile(r'^( {0,3})(`{3,}|~{3,})(.*)$')

# Hex color: #RRGGBB or RRGGBB
HEX_COLOR = re.compile(r'^#?[0-9a-f]{6}$')

# Folded YAML:   key: >[-+][1-9]?  or  key: >1[-+]?  etc.
# Matches shell: '^[[:space:]]*[[:alnum:]_-]+:[[:space:]]*>([-+][1-9]?|[1-9][-+]?)?([[:space:]]+#.*)?[[:space:]]*$'
FOLDED_YAML = re.compile(r'^[ \t]*[a-zA-Z0-9_\-]+:[ \t]*>([-+][1-9]?|[1-9][-+]?)?([ \t]+#.*)?[ \t]*$')


# ---------------------------------------------------------------------------
# Known colors — parsed from scripts/convert.sh resolve_opencode_color()
# ---------------------------------------------------------------------------

def parse_known_colors(convert_path: str) -> set[str]:
    """Extract color names from resolve_opencode_color() in convert.sh.

    Mirrors the shell pipeline:
      awk '/^resolve_opencode_color\\(\\)/{f=1; next} f && /^}/{exit} f' convert.sh \\
        | grep -oE '^ +[a-z-]+\\)' | tr -d ' )'

    Returns a set of lowercase color names, or an empty set on failure.
    """
    if not os.path.isfile(convert_path):
        return set()
    known: set[str] = set()
    in_fn = False
    # Track brace depth so we exit when the function's closing brace is found.
    brace_depth = 0
    try:
        with open(convert_path) as f:
            for raw_line in f:
                line = raw_line.rstrip('\n')
                if not in_fn:
                    if line.startswith('resolve_opencode_color()') or line.strip().startswith('resolve_opencode_color()'):
                        in_fn = True
                        brace_depth = 0
                    continue
                # Inside the function body: collect case branches.
                # A case branch in bash looks like:
                #   '    red)'
                # or
                #   '    red|crimson)'   — we want just 'red'
                stripped = line.strip()
                # Skip the function-opening line itself if we matched on declaration
                if brace_depth == 0 and stripped == '{':
                    brace_depth = 1
                    continue
                # Track braces
                brace_depth += line.count('{') - line.count('}')
                # Match a case branch
                m = re.match(r'^([a-z][a-z0-9-]*)\)', stripped)
                if m:
                    known.add(m.group(1))
                # Function closed
                if brace_depth <= 0 and '}' in line:
                    break
    except OSError:
        return set()
    return known


def _resolve_convert_path() -> str:
    """Find scripts/convert.sh relative to this file, or as given on argv path."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(script_dir, "convert.sh")


KNOWN_COLORS = parse_known_colors(_resolve_convert_path())


# ---------------------------------------------------------------------------
# Frontmatter field extraction
# ---------------------------------------------------------------------------

def get_field(field: str, frontmatter_text: str) -> str:
    """Return the value of a YAML frontmatter field (first match).

    Mirrors get_field() in lib.sh:
      - Plain scalars: join indented continuation lines with single spaces
      - Quoted scalars: strip one outer pair, handle escapes
      - Returns '' if not found
    """
    result_lines: list[str] = []
    found = False
    for line in frontmatter_text.split("\n"):
        if not found:
            m = re.match(r'^' + re.escape(field) + r':\s*(.*)', line)
            if m:
                val = m.group(1)
                found = True
                if val.strip():
                    result_lines.append(val)
            continue
        # Continuation: indented line (YAML plain scalar multi-line)
        # Must start with space or tab, and the non-whitespace part doesn't look like a new key
        if line and (line[0] == " " or line[0] == "\t"):
            result_lines.append(line.strip())
        else:
            break

    if not result_lines:
        return ""

    value = " ".join(result_lines)
    # Strip one outer pair of quotes
    if len(value) >= 2:
        if value.startswith('"') and value.endswith('"'):
            # Handle \" and \\ escapes per YAML 1.1
            value = value[1:-1].replace('\\"', '"').replace('\\\\', '\\')
        elif value.startswith("'") and value.endswith("'"):
            # '' -> ' in single-quoted scalars
            value = value[1:-1].replace("''", "'")
    return value.strip()


# ---------------------------------------------------------------------------
# Fence tracker + header classification
# ---------------------------------------------------------------------------

def classify_header(body: str) -> tuple[int, int, list[tuple[int, str, str]], list[tuple[int, str, str]]]:
    """Scan body, track markdown fenced code blocks, classify ## headers.

    Returns:
      (soul_count, agents_count, nest_errors, unclosed_errors)

    nest_errors: list of (lineno, line_text, opener_line) for the "does not nest" errors
    unclosed_errors: list of (opener_line, opener_text) for unclosed blocks

    Mirrors the while-loop fence tracking in lint-agents.sh.
    Line numbers are 1-based within the body.
    """
    soul = 0
    agents = 0
    fence_marker = ""       # char: '`' or '~'
    fence_len = 0           # length of opening run
    fence_indent = 0        # number of leading spaces on the opener (not used in closes rule, recorded)
    fence_line = 0          # 1-based line where fence opened
    in_fence = False

    nest_errors: list[tuple[int, str, str]] = []
    unclosed_errors: list[tuple[int, str, str]] = []

    for lineno, raw_line in enumerate(body.split("\n"), 1):
        line = raw_line  # don't strip — fence regex cares about leading spaces

        if in_fence:
            # Check close fence
            m = FENCE_OPEN.match(line)
            if m:
                indent, run, rest = m.group(1), m.group(2), m.group(3)
                close_marker = run[0]
                # fence_closes_p rule:
                #   same marker char, run len >= open len, 0-3 spaces indent,
                #   nothing but whitespace after the run (CommonMark rule —
                #   "```python" is content, not a closer)
                close_indent_ok = len(indent) <= 3
                same_marker = close_marker == fence_marker
                long_enough = len(run) >= fence_len
                only_whitespace_after = not rest.strip()
                if same_marker and long_enough and close_indent_ok and only_whitespace_after:
                    # Closed normally
                    in_fence = False
                    fence_marker = ""
                    fence_len = 0
                    fence_indent = 0
                    fence_line = 0
                    continue
                # Did not close → maybe an equal-or-longer run of the same marker
                # with an info string ("```python") — that's the nesting error.
                if same_marker and len(run) >= fence_len:
                    opener_repr = fence_marker * fence_len
                    nest_errors.append((lineno, line, opener_repr))
            # Not a fence line, or a fence line that isn't a closer: skip.
            continue

        # Not in a fence — check for fence opener
        m = FENCE_OPEN.match(line)
        if m:
            indent, run, rest = m.group(1), m.group(2), m.group(3)
            fence_marker = run[0]
            fence_len = len(run)
            fence_indent = len(indent)
            fence_line = lineno
            in_fence = True
            continue

        # Not in fence, not a fence — classify ## header
        if line.startswith("## "):
            header_lower = line.lower()
            if SOUL_KEYWORDS.search(header_lower):
                soul += 1
            else:
                agents += 1

    # Unclosed block
    if in_fence:
        opener_repr = fence_marker * fence_len
        opener_text = (fence_marker * fence_len)
        unclosed_errors.append((fence_line, opener_text))

    return soul, agents, nest_errors, unclosed_errors


# ---------------------------------------------------------------------------
# Frontmatter extraction
# ---------------------------------------------------------------------------

def split_frontmatter(content: str) -> tuple[str, str, list[str]] | None:
    """Split content into (frontmatter_text, body_text, all_lines).

    Returns None if no valid frontmatter fences are found.
    """
    lines = content.split("\n")
    if not lines or lines[0].strip() != "---":
        return None

    # Find closing ---
    close_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            close_idx = i
            break
    if close_idx is None:
        return None

    frontmatter_text = "\n".join(lines[1:close_idx])
    body_text = "\n".join(lines[close_idx + 1:])
    return frontmatter_text, body_text, lines


# ---------------------------------------------------------------------------
# Lint a single file
# ---------------------------------------------------------------------------

def lint_file(filepath: str, known_colors: set[str] | None = None) -> tuple[list[str], list[str]]:
    """Lint one agent markdown file.

    Returns (errors, warnings) — each a list of human-readable strings.
    Mirrors lint_file() in lint-agents.sh exactly.

    If known_colors is None, the module-level KNOWN_COLORS is used.
    """
    if known_colors is None:
        known_colors = KNOWN_COLORS

    errors: list[str] = []
    warnings: list[str] = []

    if not os.path.isfile(filepath):
        errors.append(f"ERROR {filepath}: not a file or does not exist")
        return errors, warnings

    with open(filepath, newline='') as f:
        raw = f.read()

    # 0. CRLF check
    if "\r" in raw:
        errors.append(
            f"ERROR {filepath}: CRLF line endings detected — convert to LF "
            f"(e.g. 'perl -i -pe \"s/\\r$//\" {filepath}'); repo uses LF per .gitattributes"
        )
        return errors, warnings

    # 1. Frontmatter delimiters
    split = split_frontmatter(raw)
    if split is None:
        lines = raw.split("\n")
        if not lines or lines[0].strip() != "---":
            errors.append(f"ERROR {filepath}: missing frontmatter opening ---")
            return errors, warnings
        else:
            errors.append(f"ERROR {filepath}: missing frontmatter closing ---")
            return errors, warnings

    frontmatter_text, body, all_lines = split

    if not frontmatter_text.strip():
        errors.append(f"ERROR {filepath}: empty or malformed frontmatter")
        return errors, warnings

    # 1b. Folded YAML
    for line in frontmatter_text.split("\n"):
        if FOLDED_YAML.match(line):
            errors.append(
                f"ERROR {filepath}: folded YAML frontmatter is unsupported — use a single-line scalar"
            )
            return errors, warnings

    # 2. Required frontmatter fields
    # Mirror the shell's two-step check:
    #   if ! grep -qE -- "^${field}:" <<<"$frontmatter"; then   → MISSING
    #   elif [[ ! "$(get_field "$field" "$file")" =~ [^[:space:]] ]]; then   → EMPTY
    for field in REQUIRED_FRONTMATTER:
        # Step 1: does a line starting with "<field>:" exist?
        line_exists = False
        for line in frontmatter_text.split("\n"):
            if re.match(r'^' + re.escape(field) + r':', line):
                line_exists = True
                break
        if not line_exists:
            errors.append(f"ERROR {filepath}: missing frontmatter field '{field}'")
            continue
        # Step 2: value must contain at least one non-whitespace char
        val = get_field(field, frontmatter_text)
        if not re.search(r'\S', val):
            errors.append(f"ERROR {filepath}: frontmatter field '{field}' must not be empty")

    # 2b. Color validation
    color_val = get_field("color", frontmatter_text).lower()
    if color_val and known_colors:
        is_hex = bool(HEX_COLOR.match(color_val))
        is_known = color_val in known_colors
        if not is_hex and not is_known:
            errors.append(
                f"ERROR {filepath}: color '{color_val}' is not a #RRGGBB value or "
                f"a name the converters know"
            )
            errors.append(
                f"      known names: {' '.join(sorted(known_colors))}"
            )
            errors.append(
                f"      use a hex value, or add '{color_val}' to "
                f"resolve_opencode_color() in scripts/convert.sh"
            )

    # 3. Recommended sections in body (warn only, case-insensitive)
    body_lower = body.lower()
    for section in RECOMMENDED_SECTIONS:
        if section.lower() not in body_lower:
            warnings.append(f"WARN  {filepath}: missing recommended section '{section}'")

    # 4. Word count
    body_words = len([w for w in re.split(r'\s+', body) if w])
    if body_words < 50:
        warnings.append(f"WARN  {filepath}: body seems very short (< 50 words)")

    # 5. Fence tracking + SOUL/AGENTS header classification + fence errors
    # We need the body with 1-based line numbers to emit error messages that
    # name the right line. classify_header() already does this.
    # But the shell version names lines in the ORIGINAL file (not the body),
    # because body starts after the closing ---. Let's compute the offset.
    close_line_no = 0
    for i, line in enumerate(all_lines):
        if i > 0 and line.strip() == "---":
            close_line_no = i + 1  # 1-based
            break

    soul_count, agents_count, nest_errors, unclosed_errors = classify_header(body)

    for lineno_in_body, line_text, opener_repr in nest_errors:
        file_lineno = close_line_no + lineno_in_body
        errors.append(
            f"ERROR {filepath}:{file_lineno}: '{line_text}' inside the block "
            f"opened at line {close_line_no + lineno_in_body_of_opener(body, opener_repr) - 1} does not nest — "
            f"the next bare {opener_repr} closes the outer block instead"
        )
        errors.append(
            f"      fence the outer block with a longer run "
            f"(e.g. {opener_repr}{opener_repr[0]}markdown ... {opener_repr}{opener_repr[0]}) "
            f"so the inner ones stay inside it"
        )

    for opener_line_in_body, opener_text in unclosed_errors:
        file_lineno = close_line_no + opener_line_in_body
        errors.append(
            f"ERROR {filepath}:{file_lineno}: code block is never closed — "
            f"everything after line {file_lineno} renders as code"
        )

    if soul_count == 0:
        warnings.append(f"WARN  {filepath}: no section headers map to SOUL.md in convert.sh")
    if agents_count == 0:
        warnings.append(f"WARN  {filepath}: no section headers map to AGENTS.md in convert.sh")

    return errors, warnings


def lineno_in_body_of_opener(body: str, opener_repr: str) -> int:
    """Find the 1-based line number in body where opener_repr was first opened.

    Used by the nest error to point at the correct "opened at line N".
    Mirrors lint-agents.sh's fence_line variable.
    """
    marker_char = opener_repr[0]
    run_len = len(opener_repr)
    for lineno, raw_line in enumerate(body.split("\n"), 1):
        m = FENCE_OPEN.match(raw_line)
        if m and m.group(2)[0] == marker_char and len(m.group(2)) >= run_len:
            return lineno
    return 0


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]

    if argv:
        files = list(argv)
    else:
        files: list[str] = []
        for div in AGENT_DIRS:
            div_path = os.path.abspath(div)
            if os.path.isdir(div_path):
                files.extend(sorted(glob.glob(os.path.join(div_path, "**", "*.md"), recursive=True)))

    if not files:
        print("No agent files found.")
        return 1

    errors = 0
    warnings = 0

    print(f"Linting {len(files)} agent files...\n")

    for f in files:
        errs, warns = lint_file(f)
        for e in errs:
            print(e)
            errors += 1
        for w in warns:
            print(w)
            warnings += 1

    print(f"\nResults: {errors} error(s), {warnings} warning(s) in {len(files)} files.")

    if errors > 0:
        print("FAILED: fix the errors above before merging.")
        return 1
    else:
        print("PASSED")
        return 0


if __name__ == "__main__":
    sys.exit(main())
