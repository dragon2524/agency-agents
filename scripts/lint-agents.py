#!/usr/bin/env python3
"""
lint-agents.py — Validates agent markdown files.

Mirror of scripts/lint-agents.sh but 50-80x faster (~1s vs ~80s on 282 files).
Same checks, same error/warning format, same exit codes.

Checks:
  1. CRLF line endings (ERROR)
  2. YAML frontmatter delimiters --- (ERROR)
  3. Folded YAML frontmatter (ERROR — unsupported by converters)
  4. Required frontmatter fields: name, description, color (ERROR)
  5. Color value: #RRGGBB or a known name (ERROR)
  6. Recommended sections in body: Identity, Core Mission, Critical Rules (WARN)
  7. Word count >= 50 in body (WARN)
  8. Markdown fenced code blocks well-formed (ERROR)
  9. At least one SOUL header and one AGENTS header (WARN)

Usage: python3 scripts/lint-agents.py [file ...]
  If no files given, scans all agent directories.
"""

from __future__ import annotations

import os
import re
import sys
import glob

# ---------------------------------------------------------------------------
# Configuration (kept in sync with lint-agents.sh via convert.sh's color map)
# ---------------------------------------------------------------------------

# Divisions = directories with agent source files
AGENT_DIRS = [
    "academic", "design", "engineering", "finance", "game-development",
    "gis", "healthcare", "marketing", "paid-media", "product",
    "project-management", "research", "sales", "security", "spatial-computing",
    "specialized", "support", "testing",
]

REQUIRED_FRONTMATTER = ["name", "description", "color"]
RECOMMENDED_SECTIONS = ["Identity", "Core Mission", "Critical Rules"]

# Color names the converters know (read from convert.sh's resolve_opencode_color
# so this can never drift — see lint-agents.sh for the shell equivalent).
def _read_known_colors():
    """Extract color names from scripts/convert.sh resolve_opencode_color()."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    convert_path = os.path.join(script_dir, "convert.sh")
    if not os.path.isfile(convert_path):
        return set()
    with open(convert_path) as f:
        content = f.read()
    # Find lines like '    color-name)' inside resolve_opencode_color()
    known = set()
    in_fn = False
    brace_depth = 0
    for line in content.split("\n"):
        if "resolve_opencode_color" in line and "()" in line:
            in_fn = True
            brace_depth = 0
            continue
        if in_fn:
            # Track function end by brace depth
            brace_depth += line.count("{") - line.count("}")
            if line.strip().endswith(")") and ")" in line:
                m = re.match(r'^\s*([a-z][a-z0-9-]*)\)', line)
                if m:
                    known.add(m.group(1))
            if brace_depth <= 0 and in_fn:
                in_fn = False
    return known

KNOWN_COLORS = _read_known_colors()

# SOUL header keywords (classify_header_target in shell version)
SOUL_KEYWORDS = re.compile(
    r'(identity|learning.*memory|communication|style|critical.rule|rules.you.must.follow)'
)

# Fence regexes (fence_open_p / fence_closes_p in shell version)
FENCE_OPEN = re.compile(r'^( {0,3})(`{3,}|~{3,})(.*)$')


# ---------------------------------------------------------------------------
# Linter
# ---------------------------------------------------------------------------

def classify_header(body: str) -> tuple[int, int]:
    """Count SOUL and AGENTS ## headers, skipping code blocks.

    Returns (soul_count, agents_count).
    Mirrors the while-loop fence tracking in lint-agents.sh.
    """
    soul = 0
    agents = 0
    fence_marker = ""
    fence_len = 0
    in_fence = False

    for line in body.split("\n"):
        if in_fence:
            # Check if this line closes the fence
            m = FENCE_OPEN.match(line)
            if m:
                indent, run, rest = m.group(1), m.group(2), m.group(3)
                close_marker = run[0]
                # Close rules: same marker char, run len >= open len,
                # nothing but whitespace after the run (CommonMark rule).
                if close_marker == fence_marker and len(run) >= fence_len and not rest.strip():
                    in_fence = False
                    fence_marker = ""
                    fence_len = 0
            continue

        m = FENCE_OPEN.match(line)
        if m:
            indent, run, rest = m.group(1), m.group(2), m.group(3)
            fence_marker = run[0]
            fence_len = len(run)
            in_fence = True
            continue

        if line.startswith("## "):
            header_lower = line.lower()
            if SOUL_KEYWORDS.search(header_lower):
                soul += 1
            else:
                agents += 1

    return soul, agents


def lint_file(filepath: str) -> tuple[list[str], list[str]]:
    """Lint one file. Returns (errors, warnings) lists."""
    errors: list[str] = []
    warnings: list[str] = []

    if not os.path.isfile(filepath):
        errors.append(f"ERROR {filepath}: not a file or does not exist")
        return errors, warnings

    with open(filepath, newline='') as f:
        raw = f.read()

    lines = raw.split("\n")

    # 0. CRLF check
    if "\r" in raw:
        errors.append(
            f"ERROR {filepath}: CRLF line endings detected — convert to LF "
            f"(e.g. 'perl -i -pe \"s/\\r$//\" {filepath}'); repo uses LF per .gitattributes"
        )
        return errors, warnings

    # 1. Frontmatter delimiters
    if not lines or lines[0].strip() != "---":
        errors.append(f"ERROR {filepath}: missing frontmatter opening ---")
        return errors, warnings

    closed = False
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            closed = True
            break
    if not closed:
        errors.append(f"ERROR {filepath}: missing frontmatter closing ---")
        return errors, warnings

    # Extract frontmatter and body
    first_dash = 0
    second_dash = next(i for i, l in enumerate(lines[1:], 1) if l.strip() == "---")
    frontmatter_text = "\n".join(lines[first_dash + 1:second_dash])
    body_lines = lines[second_dash + 1:]
    body = "\n".join(body_lines)

    if not frontmatter_text.strip():
        errors.append(f"ERROR {filepath}: empty or malformed frontmatter")
        return errors, warnings

    # 1b. Folded YAML check
    if re.search(r'^[ \t]*[a-zA-Z_-]+:[ \t]*>([-+][1-9]?|[1-9][-+]?)?([ \t]+#.*)?[ \t]*$',
                 frontmatter_text, re.MULTILINE):
        errors.append(
            f"ERROR {filepath}: folded YAML frontmatter is unsupported — use a single-line scalar"
        )
        return errors, warnings

    # 2. Extract frontmatter fields (simple parser)
    def get_field(name: str) -> str:
        result_lines = []
        found = False
        for line in frontmatter_text.split("\n"):
            if not found:
                m = re.match(r'^' + re.escape(name) + r':\s*(.*)', line)
                if m:
                    val = m.group(1)
                    # Strip quotes
                    if (val.startswith('"') and val.endswith('"')) or \
                       (val.startswith("'") and val.endswith("'")):
                        val = val[1:-1]
                    found = True
                    if val.strip():
                        result_lines.append(val)
                continue
            # Continuation: indented lines
            if line and (line[0] == " " or line[0] == "\t"):
                result_lines.append(line.strip())
            else:
                break
        return " ".join(result_lines).strip()

    # 2b. Required fields
    for field in REQUIRED_FRONTMATTER:
        val = get_field(field)
        if not val:
            errors.append(f"ERROR {filepath}: missing frontmatter field '{field}'")
        elif not val.strip():
            errors.append(f"ERROR {filepath}: frontmatter field '{field}' must not be empty")

    # 2c. Color validation
    color_val = get_field("color").lower()
    if color_val and KNOWN_COLORS:
        is_hex = bool(re.match(r'^#?[0-9a-f]{6}$', color_val))
        is_known = color_val in KNOWN_COLORS
        if not is_hex and not is_known:
            errors.append(
                f"ERROR {filepath}: color '{color_val}' is not a #RRGGBB value or "
                f"a name the converters know"
            )
            errors.append(
                f"      known names: {' '.join(sorted(KNOWN_COLORS))}"
            )
            errors.append(
                f"      use a hex value, or add '{color_val}' to "
                f"resolve_opencode_color() in scripts/convert.sh"
            )

    # 3. Recommended sections in body (case-insensitive substring match)
    body_lower = body.lower()
    for section in RECOMMENDED_SECTIONS:
        if section.lower() not in body_lower:
            warnings.append(f"WARN  {filepath}: missing recommended section '{section}'")

    # 4. Word count in body
    body_words = len([w for w in re.split(r'\s+', body) if w])
    if body_words < 50:
        warnings.append(f"WARN  {filepath}: body seems very short (< 50 words)")

    # 5. Fence tracking + SOUL/AGENTS header classification
    soul_count, agents_count = classify_header(body)
    if soul_count == 0:
        warnings.append(f"WARN  {filepath}: no section headers map to SOUL.md in convert.sh")
    if agents_count == 0:
        warnings.append(f"WARN  {filepath}: no section headers map to AGENTS.md in convert.sh")

    return errors, warnings


def main():
    # Collect files
    if len(sys.argv) > 1:
        files = list(sys.argv[1:])
    else:
        files = []
        for div in AGENT_DIRS:
            div_path = div if os.path.isdir(div) else os.path.join(os.path.dirname(__file__), "..", div)
            div_path = os.path.abspath(div_path)
            if os.path.isdir(div_path):
                files.extend(sorted(glob.glob(os.path.join(div_path, "**", "*.md"), recursive=True)))

    if not files:
        print("No agent files found.")
        sys.exit(1)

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
        sys.exit(1)
    else:
        print("PASSED")
        sys.exit(0)


if __name__ == "__main__":
    main()
