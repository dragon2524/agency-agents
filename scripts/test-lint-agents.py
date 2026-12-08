#!/usr/bin/env python3
"""
Unit tests for scripts/lint-agents.py

Run with:  python3 -m pytest scripts/test-lint-agents.py -v
           python3 scripts/test-lint-agents.py  (also works — uses unittest)

Covers every check the linter performs, at the smallest pure-function /
single-file-fixture boundary:

  1. parse_known_colors       — color-name extraction from convert.sh
  2. get_field                — frontmatter field parsing (plain, quoted, folded)
  3. split_frontmatter        — frontmatter/body splitting
  4. classify_header          — fence tracker + SOUL/AGENTS classification
  5. lint_file                — end-to-end per-file validation
     • ERROR cases:
       - CRLF line endings
       - missing opening ---
       - missing closing ---
       - empty frontmatter
       - folded YAML (>)
       - missing required field
       - empty required field
       - unknown color name
       - non-existent file
       - nested fence at equal length
       - unclosed fence
     • WARN cases:
       - missing Identity
       - missing Core Mission
       - missing Critical Rules
       - short body (< 50 words)
       - no SOUL headers
       - no AGENTS headers
"""

from __future__ import annotations

import os
import sys
import tempfile
import textwrap
import unittest

# Allow importing lint-agents.py (hyphenated filename — not a valid import name).
import importlib.util as _ilu
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_py_path = os.path.join(_THIS_DIR, "lint-agents.py")
_spec = _ilu.spec_from_file_location("lint_agents", _py_path)
if _spec is None or _spec.loader is None:
    raise ImportError(f"Cannot load {_py_path}")
la = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(la)

SCRIPTS_DIR = _THIS_DIR
WORKSPACE_DIR = os.path.dirname(_THIS_DIR)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def write_agent(path: str, *, fm: str = "", body: str = "") -> str:
    """Write a minimal agent file. Returns the path.

    fm:   YAML frontmatter content (without the surrounding ---)
    body: Markdown body content
    """
    content = f"---\n{fm}\n---\n{body}"
    with open(path, "w", newline="") as f:
        f.write(content)
    return path


def make_good_fm(name: str = "Test Agent", color: str = "blue") -> str:
    """A minimal valid frontmatter for happy-path tests."""
    return textwrap.dedent(f"""\
        name: {name}
        description: A short description of this test agent.
        color: {color}
    """).strip()


def make_good_body() -> str:
    """A body that clears every WARN threshold: all three sections, >50 words,
    at least one SOUL and one AGENTS header."""
    return textwrap.dedent("""\
        ## Identity
        I am a specialized test agent built to validate the linter's good path.
        My personality is calm, precise, and never rushes to conclusions.
        I pay close attention to detail and always double check my work before
        delivering anything to the user or to downstream systems.

        ## Core Mission
        My core mission is to help users by producing well structured outputs
        and keeping the process smooth. I focus on being useful, being clear,
        and being reliable in every interaction.

        ## Critical Rules
        Never skip validation. Always confirm before destructive changes.
        Respect the user's time by being concise when concision is asked for.

        ## Additional Capabilities
        I can also do other useful things when needed by the user.
    """).strip()


class LintHelperMixin:
    """Shared fixture: a temp directory that auto-cleans itself."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def path(self, filename: str) -> str:
        return os.path.join(self.tmp.name, filename)

    def lint(self, filename: str) -> tuple[list[str], list[str]]:
        return la.lint_file(self.path(filename))

    def assertErrors(self, errs: list[str], count: int, *patterns: str):
        """Check that errs has exactly `count` entries, and each pattern matches."""
        self.assertEqual(len(errs), count, f"Expected {count} errors, got {len(errs)}:\n" + "\n".join(errs))
        for p in patterns:
            self.assertTrue(any(p in e for e in errs), f"No error contains {p!r}:\n" + "\n".join(errs))

    def assertWarnings(self, warns: list[str], count: int, *patterns: str):
        self.assertEqual(len(warns), count, f"Expected {count} warnings, got {len(warns)}:\n" + "\n".join(warns))
        for p in patterns:
            self.assertTrue(any(p in w for w in warns), f"No warning contains {p!r}:\n" + "\n".join(warns))

    def assertClean(self, errs: list[str], warns: list[str]):
        self.assertEqual(errs, [], f"Unexpected errors:\n" + "\n".join(errs))
        self.assertEqual(warns, [], f"Unexpected warnings:\n" + "\n".join(warns))


# ===================================================================
# 1. parse_known_colors
# ===================================================================

class TestParseKnownColors(unittest.TestCase):

    def test_reads_convert_sh_colors(self):
        convert_path = os.path.join(SCRIPTS_DIR, "convert.sh")
        colors = la.parse_known_colors(convert_path)
        self.assertIn("blue", colors)
        self.assertIn("slate", colors)
        self.assertIn("navy", colors)
        # Should have 23 colors per our earlier extraction
        self.assertGreaterEqual(len(colors), 20)

    def test_returns_empty_set_on_missing_file(self):
        colors = la.parse_known_colors("/nonexistent/path/convert.sh")
        self.assertEqual(colors, set())


# ===================================================================
# 2. get_field
# ===================================================================

class TestGetField(unittest.TestCase):

    def test_plain_scalar(self):
        text = "name: Alice\ndescription: A test"
        self.assertEqual(la.get_field("name", text), "Alice")

    def test_quoted_double(self):
        text = 'name: "Alice Smith"\ndescription: hi'
        self.assertEqual(la.get_field("name", text), "Alice Smith")

    def test_quoted_single(self):
        text = "name: 'O''Brien'"
        self.assertEqual(la.get_field("name", text), "O'Brien")

    def test_double_escapes(self):
        text = 'name: "say \\"hi\\""'
        self.assertEqual(la.get_field("name", text), 'say "hi"')

    def test_missing_field(self):
        text = "name: Alice"
        self.assertEqual(la.get_field("color", text), "")

    def test_empty_value(self):
        text = "name: \ncolor: blue"
        # name value is empty — depends on exact parsing; let's check actual behavior
        val = la.get_field("name", text)
        self.assertEqual(val.strip(), "")

    def test_continuation_lines_joined(self):
        text = textwrap.dedent("""\
            description: A long
              description that
              spans lines
            color: blue
        """)
        self.assertEqual(la.get_field("description", text), "A long description that spans lines")

    def test_first_match_only(self):
        text = "name: First\nname: Second"
        self.assertEqual(la.get_field("name", text), "First")


# ===================================================================
# 3. split_frontmatter
# ===================================================================

class TestSplitFrontmatter(unittest.TestCase):

    def test_valid(self):
        result = la.split_frontmatter("---\nname: A\n---\nbody here")
        self.assertIsNotNone(result)
        fm, body, lines = result
        self.assertEqual(fm, "name: A")
        self.assertEqual(body, "body here")

    def test_no_opening(self):
        self.assertIsNone(la.split_frontmatter("name: A\n---\nbody"))

    def test_no_closing(self):
        self.assertIsNone(la.split_frontmatter("---\nname: A\nbody"))

    def test_empty_after_close(self):
        result = la.split_frontmatter("---\nname: A\n---\n")
        self.assertIsNotNone(result)
        _, body, _ = result
        self.assertEqual(body, "")


# ===================================================================
# 4. classify_header — fence tracker + SOUL/AGENTS
# ===================================================================

class TestClassifyHeader(unittest.TestCase):

    def test_basic_classification(self):
        body = "## Identity\ni1\n## Some Topic\na1\n## Critical Rules\nc1\n"
        soul, agents, nest, unclosed = la.classify_header(body)
        self.assertEqual(soul, 2)     # Identity + Critical Rules
        self.assertEqual(agents, 1)   # Some Topic
        self.assertEqual(nest, [])
        self.assertEqual(unclosed, [])

    def test_communication_is_soul(self):
        body = "## Communication Style\nc\n## Engineering\nengine\n"
        soul, agents, _, _ = la.classify_header(body)
        self.assertEqual(soul, 1)
        self.assertEqual(agents, 1)

    def test_learning_memory_is_soul(self):
        body = "## Learning and Memory\nlm\n## Tools\nt\n"
        soul, agents, _, _ = la.classify_header(body)
        self.assertEqual(soul, 1)

    def test_case_insensitive(self):
        body = "## IDENTITY\ni\n## CRITICAL RULES YOU MUST FOLLOW\ncr\n## Something\nx\n"
        soul, agents, _, _ = la.classify_header(body)
        self.assertEqual(soul, 2)
        self.assertEqual(agents, 1)

    def test_code_fence_excludes_inside_headings(self):
        body = textwrap.dedent("""\
            ## Identity
            hi
            ```python
            ## fake heading inside code
            x = 1
            ```
            ## Core Mission
            real mission
        """)
        soul, agents, _, _ = la.classify_header(body)
        # The fake "##" inside ```python should not count.
        # Identity → SOUL; Core Mission → AGENTS (NOT in SOUL keywords).
        self.assertEqual(soul, 1)
        self.assertEqual(agents, 1)

    def test_tilde_fence(self):
        body = textwrap.dedent("""\
            ## Identity
            hi
            ~~~
            ## inside
            ~~~
            ## Mission
            real
        """)
        soul, agents, _, _ = la.classify_header(body)
        # Identity → SOUL; Mission → AGENTS.
        self.assertEqual(soul, 1)
        self.assertEqual(agents, 1)

    def test_four_backtick_fence(self):
        body = textwrap.dedent("""\
            ## Identity
            hi
            ````
            ## inside
            ```still inside
            ````
            ## Mission
            real
        """)
        soul, agents, _, _ = la.classify_header(body)
        # Identity → SOUL; Mission → AGENTS.
        self.assertEqual(soul, 1)
        self.assertEqual(agents, 1)

    def test_nested_equal_length_fence_error(self):
        body = textwrap.dedent("""\
            ## Identity
            hi
            ```markdown
            report
            ```bash
            npm test
            ```
            ## Mission
        """)
        soul, agents, nest, unclosed = la.classify_header(body)
        # ```bash (same 3-backtick length as opener) is a nesting error.
        # The bare ``` correctly closes ```markdown — nothing left unclosed.
        self.assertTrue(len(nest) >= 1, "Should report nesting error")
        self.assertEqual(unclosed, [])
        self.assertEqual(soul, 1)     # Identity
        self.assertEqual(agents, 1)   # Mission

    def test_unclosed_fence(self):
        body = textwrap.dedent("""\
            ## Identity
            hi
            ```python
            def f():
                pass
        """)
        soul, agents, nest, unclosed = la.classify_header(body)
        self.assertTrue(len(unclosed) >= 1, f"Should report unclosed fence, got {unclosed}")

    def test_indented_closing_fence_is_valid(self):
        """CommonMark: a closing fence may have up to 3 spaces of indentation
        regardless of the opener's indent. This previously caused false positives."""
        body = textwrap.dedent("""\
            ## Identity
            hi
            ```text
            code
              ```
            ## Mission
            real
        """)
        soul, agents, nest, unclosed = la.classify_header(body)
        self.assertEqual(nest, [])
        self.assertEqual(unclosed, [])
        # Identity → SOUL; Mission → AGENTS.
        self.assertEqual(soul, 1)
        self.assertEqual(agents, 1)

    def test_underscore_in_header_keywords(self):
        """'critical.rule' regex should also match 'critical_rules' since . matches _."""
        body = "## Critical_Rules\nr\n## Other\no\n"
        soul, agents, _, _ = la.classify_header(body)
        self.assertEqual(soul, 1)


# ===================================================================
# 5. lint_file — ERROR cases
# ===================================================================

class TestLintFileErrors(LintHelperMixin, unittest.TestCase):

    def test_nonexistent_file(self):
        errs, warns = la.lint_file(self.path("does-not-exist.md"))
        self.assertErrors(errs, 1, "not a file or does not exist")

    def test_crlf_line_endings(self):
        p = self.path("crlf.md")
        with open(p, "wb") as f:
            f.write(b"---\r\nname: A\r\n---\r\nbody\r\n")
        errs, warns = la.lint_file(p)
        self.assertErrors(errs, 1, "CRLF line endings")

    def test_missing_opening_dashes(self):
        """File has closing --- but NOT opening --- → split_frontmatter returns None."""
        p = self.path("no-open.md")
        with open(p, "w") as f:
            f.write("name: A\n---\nbody\n")
        errs, warns = la.lint_file(p)
        self.assertErrors(errs, 1, "missing frontmatter opening ---")

    def test_missing_closing_dashes(self):
        p = self.path("no-close.md")
        with open(p, "w") as f:
            f.write("---\nname: A\nbody\n")  # no second ---
        errs, warns = la.lint_file(p)
        self.assertErrors(errs, 1, "missing frontmatter closing ---")

    def test_empty_frontmatter(self):
        p = self.path("empty-fm.md")
        with open(p, "w") as f:
            f.write("---\n---\nbody\n")
        errs, warns = la.lint_file(p)
        self.assertErrors(errs, 1, "empty or malformed frontmatter")

    def test_folded_yaml_indicator(self):
        fm = textwrap.dedent("""\
            name: A
            description: >
              folded block scalar
            color: blue
        """)
        write_agent(self.path("folded.md"), fm=fm, body=make_good_body())
        errs, warns = self.lint("folded.md")
        self.assertErrors(errs, 1, "folded YAML")

    def test_folded_yaml_strip_chomping(self):
        fm = textwrap.dedent("""\
            name: A
            description: >-
              folded
            color: blue
        """)
        write_agent(self.path("folded2.md"), fm=fm, body=make_good_body())
        errs, warns = self.lint("folded2.md")
        self.assertErrors(errs, 1, "folded YAML")

    def test_folded_yaml_with_block(self):
        fm = textwrap.dedent("""\
            name: A
            description: |
              literal block
            color: blue
        """)
        write_agent(self.path("literal.md"), fm=fm, body=make_good_body())
        errs, warns = self.lint("literal.md")
        # | is a literal block, different from > folded; should NOT error as folded
        # But does it still fail? Let's check — the shell linter only rejects >, not |.
        # Actually looking at the shell regex: it only matches '>' not '|'.
        # So this file should be fine as far as folded YAML check is concerned.
        self.assertNotIn("folded YAML", "\n".join(errs))

    def test_missing_required_field_name(self):
        fm = "description: hi\ncolor: blue"   # missing 'name:'
        write_agent(self.path("missing-name.md"), fm=fm, body=make_good_body())
        errs, warns = self.lint("missing-name.md")
        self.assertErrors(errs, 1, "missing frontmatter field 'name'")

    def test_missing_required_field_color(self):
        fm = "name: A\ndescription: hi"   # missing 'color:'
        write_agent(self.path("missing-color.md"), fm=fm, body=make_good_body())
        errs, warns = self.lint("missing-color.md")
        self.assertErrors(errs, 1, "missing frontmatter field 'color'")

    def test_missing_all_three_fields(self):
        # fm="" produces empty frontmatter between --- and ---, so the linter
        # returns early with a single "empty or malformed frontmatter" error
        # instead of three individual field-missing errors.
        write_agent(self.path("missing-all.md"), fm="", body=make_good_body())
        errs, warns = self.lint("missing-all.md")
        self.assertErrors(errs, 1, "empty or malformed frontmatter")

    def test_empty_name_value(self):
        fm = "name: \ndescription: hi\ncolor: blue"
        write_agent(self.path("empty-name.md"), fm=fm, body=make_good_body())
        errs, warns = self.lint("empty-name.md")
        self.assertErrors(errs, 1, "frontmatter field 'name' must not be empty")

    def test_unknown_color_name(self):
        fm = make_good_fm(color="not-a-real-color-xyz")
        write_agent(self.path("bad-color.md"), fm=fm, body=make_good_body())
        errs, warns = self.lint("bad-color.md")
        # Python linter emits 3 lines: main ERROR + known names hint + suggestion.
        self.assertEqual(len(errs), 3)
        self.assertTrue(
            any("not a #RRGGBB" in e for e in errs),
            f"Should mention #RRGGBB. Errors: {errs}"
        )

    def test_hex_color_accepted(self):
        fm = make_good_fm(color="#ff5733")
        write_agent(self.path("hex-color.md"), fm=fm, body=make_good_body())
        errs, warns = self.lint("hex-color.md")
        # Should have no color-related error — warn about missing sections maybe
        self.assertFalse(any("color" in e.lower() for e in errs),
                         f"Hex color should be accepted. Errors: {errs}")

    def test_known_color_name_accepted(self):
        fm = make_good_fm(color="slate")   # in KNOWN_COLORS
        write_agent(self.path("good-color.md"), fm=fm, body=make_good_body())
        errs, warns = self.lint("good-color.md")
        self.assertFalse(any("color" in e.lower() for e in errs))

    def test_nested_equal_length_fence(self):
        body = textwrap.dedent("""\
            ## Identity
            Enough words to clear the short-body warning, repeated so the linter has a
            body to read: this fixture exists to check how fenced code blocks are parsed.
            ## Core Mission
            Show a template.
            ## Critical Rules
            Keep fences balanced.
            ### Template
            ```markdown
            # Report
            ```bash
            npm test
            ```
            ## Findings
            ```
        """)
        write_agent(self.path("nested.md"), fm=make_good_fm(), body=body)
        errs, warns = self.lint("nested.md")
        self.assertTrue(any("does not nest" in e for e in errs),
                        f"Should report nesting error. Errors: {errs}")

    def test_unclosed_fence(self):
        body = textwrap.dedent("""\
            ## Identity
            Enough words to clear the short-body warning, repeated so the linter has a
            body to read: this fixture exists to check how fenced code blocks are parsed.
            ## Core Mission
            Show a template.
            ## Critical Rules
            Keep fences balanced.
            ### Layout
            ```
            css/
            js/
        """)
        write_agent(self.path("unclosed.md"), fm=make_good_fm(), body=body)
        errs, warns = self.lint("unclosed.md")
        self.assertTrue(any("is never closed" in e for e in errs),
                        f"Should report unclosed fence. Errors: {errs}")


# ===================================================================
# 6. lint_file — WARN cases
# ===================================================================

class TestLintFileWarnings(LintHelperMixin, unittest.TestCase):

    def test_good_file_no_warnings(self):
        write_agent(self.path("good.md"), fm=make_good_fm(), body=make_good_body())
        errs, warns = self.lint("good.md")
        self.assertClean(errs, warns)

    def test_missing_identity_section(self):
        body = textwrap.dedent("""\
            ## Core Mission
            Some mission text that is long enough to count as many words so the
            word count threshold clears without needing much else here.

            ## Critical Rules
            Some rules text that is also long enough to count as many words and
            clear the word count threshold with all the extra filler words added.

            ## Other Topic
            Something else here.
        """)
        write_agent(self.path("no-identity.md"), fm=make_good_fm(), body=body)
        errs, warns = self.lint("no-identity.md")
        self.assertErrors(errs, 0)
        self.assertTrue(any("Identity" in w for w in warns),
                        f"Should warn about missing Identity. Warnings: {warns}")

    def test_missing_core_mission_section(self):
        body = textwrap.dedent("""\
            ## Identity
            I am someone with words to spare for the word count threshold so this
            body won't be flagged as short. I talk a lot and say nothing useful.

            ## Critical Rules
            Some rules text that is also long enough to count as many words and
            clear the word count threshold with all the extra filler words added.
        """)
        write_agent(self.path("no-mission.md"), fm=make_good_fm(), body=body)
        errs, warns = self.lint("no-mission.md")
        self.assertErrors(errs, 0)
        self.assertTrue(any("Core Mission" in w for w in warns),
                        f"Should warn about missing Core Mission. Warnings: {warns}")

    def test_missing_critical_rules_section(self):
        body = textwrap.dedent("""\
            ## Identity
            I am someone with words to spare for the word count threshold so this
            body won't be flagged as short. I talk a lot and say nothing useful.

            ## Core Mission
            Some mission text that is long enough to count as many words so the
            word count threshold clears without needing much else here.
        """)
        write_agent(self.path("no-rules.md"), fm=make_good_fm(), body=body)
        errs, warns = self.lint("no-rules.md")
        self.assertErrors(errs, 0)
        self.assertTrue(any("Critical Rules" in w for w in warns),
                        f"Should warn about missing Critical Rules. Warnings: {warns}")

    def test_short_body_warning(self):
        body = "## Identity\nShort.\n## Core Mission\nTiny.\n## Critical Rules\nNope.\n"
        write_agent(self.path("short.md"), fm=make_good_fm(), body=body)
        errs, warns = self.lint("short.md")
        self.assertErrors(errs, 0)
        self.assertTrue(any("very short" in w for w in warns),
                        f"Should warn about short body. Warnings: {warns}")

    def test_no_soul_headers(self):
        """Only AGENTS-style headers → no SOUL headers → warn."""
        body = textwrap.dedent("""\
            ## Architecture Decision
            Architecture decision text that is long enough to count as many words
            so the word count threshold clears without needing much else here.

            ## Configuration
            Config text that is also long enough. Add filler words to hit 50+.
            More filler words here to make sure we are well above threshold.
        """)
        write_agent(self.path("no-soul.md"), fm=make_good_fm(), body=body)
        errs, warns = self.lint("no-soul.md")
        self.assertErrors(errs, 0)
        self.assertTrue(any("SOUL.md" in w for w in warns),
                        f"Should warn about no SOUL headers. Warnings: {warns}")

    def test_no_agents_headers(self):
        """Only SOUL-style headers → no AGENTS headers → warn."""
        body = textwrap.dedent("""\
            ## Identity
            I am someone with words to spare for the word count threshold so this
            body won't be flagged as short. I talk a lot and say nothing useful.

            ## Communication Style
            I communicate in a clear and helpful manner with everyone I interact
            with every single day of the week without exception.

            ## Critical Rules You Must Follow
            Some rules text that is also long enough to count as many words and
            clear the word count threshold with all the extra filler words added.
        """)
        write_agent(self.path("no-agents.md"), fm=make_good_fm(), body=body)
        errs, warns = self.lint("no-agents.md")
        self.assertErrors(errs, 0)
        self.assertTrue(any("AGENTS.md" in w for w in warns),
                        f"Should warn about no AGENTS headers. Warnings: {warns}")

    def test_all_sections_match_substring(self):
        """Section matching is case-insensitive substring, not exact title match."""
        body = textwrap.dedent("""\
            ## Identity & Memory
            Has the substring "Identity" so it counts. Enough words here.
            Keep going keep going keep going keep going keep going keep going.
            More words more words more words to hit the threshold.

            ## Core Mission & Purpose
            Has "Core Mission" substring. More words to be sure we're over 50.

            ## Critical Rules You Must Follow
            Has "Critical Rules" substring. More words filler filler filler filler.

            ## AGENTS Stuff
            An AGENTS header so we don't get that warning either.
        """)
        write_agent(self.path("substring-match.md"), fm=make_good_fm(), body=body)
        errs, warns = self.lint("substring-match.md")
        self.assertErrors(errs, 0)
        self.assertWarnings(warns, 0)


# ===================================================================
# 7. End-to-end — main() exit code contract
# ===================================================================

class TestMainExitCodes(LintHelperMixin, unittest.TestCase):

    def test_good_file_exits_0(self):
        p = self.path("good.md")
        write_agent(p, fm=make_good_fm(), body=make_good_body())
        rc = la.main([p])
        self.assertEqual(rc, 0)

    def test_bad_file_exits_1(self):
        p = self.path("bad.md")
        write_agent(p, fm="", body="")   # empty frontmatter → ERROR
        rc = la.main([p])
        self.assertEqual(rc, 1)


# ===================================================================
# 8. Cross-check: lint-agents.py output == lint-agents.sh output
# ===================================================================

class TestShellParity(LintHelperMixin, unittest.TestCase):

    def runShell(self, filepath: str) -> tuple[list[str], list[str]]:
        """Run the shell linter on filepath, return (errors, warnings)."""
        import subprocess
        r = subprocess.run(
            ["bash", os.path.join(SCRIPTS_DIR, "lint-agents.sh"), filepath],
            capture_output=True, text=True
        )
        lines = r.stdout.strip().split("\n")
        errs = [l for l in lines if l.startswith("ERROR")]
        warns = [l for l in lines if l.startswith("WARN")]
        return errs, warns

    def runPy(self, filepath: str) -> tuple[list[str], list[str]]:
        """Run the Python linter on filepath, return (errors, warnings)."""
        import subprocess
        r = subprocess.run(
            ["python3", os.path.join(SCRIPTS_DIR, "lint-agents.py"), filepath],
            capture_output=True, text=True
        )
        lines = r.stdout.strip().split("\n")
        errs = [l for l in lines if l.startswith("ERROR")]
        warns = [l for l in lines if l.startswith("WARN")]
        return errs, warns

    def test_parity_on_good_file(self):
        p = self.path("good.md")
        write_agent(p, fm=make_good_fm(), body=make_good_body())
        py_e, py_w = self.runPy(p)
        sh_e, sh_w = self.runShell(p)
        self.assertEqual(len(py_e), len(sh_e), f"Error count mismatch: py={py_e} sh={sh_e}")
        self.assertEqual(len(py_w), len(sh_w), f"Warning count mismatch: py={py_w} sh={sh_w}")

    def test_parity_on_missing_fields(self):
        p = self.path("bad.md")
        write_agent(p, fm="", body=make_good_body())
        py_e, py_w = self.runPy(p)
        sh_e, sh_w = self.runShell(p)
        self.assertEqual(len(py_e), len(sh_e))
        self.assertEqual(len(py_w), len(sh_w))

    def test_parity_on_unclosed_fence(self):
        body = textwrap.dedent("""\
            ## Identity
            Enough words to clear the short-body warning repeated so the linter
            has a body to read: this fixture exists to check fenced code blocks.
            ## Core Mission
            Show a template.
            ## Critical Rules
            Keep fences balanced.
            ### Layout
            ```
            css/
            js/
        """)
        p = self.path("unclosed.md")
        write_agent(p, fm=make_good_fm(), body=body)
        py_e, py_w = self.runPy(p)
        sh_e, sh_w = self.runShell(p)
        self.assertEqual(len(py_e), len(sh_e),
                         f"Error count mismatch. py={py_e}\nsh={sh_e}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
