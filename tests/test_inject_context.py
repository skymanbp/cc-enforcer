"""Tests for hooks/scripts/inject_context.py.

The script is purely additive (always exits 0, only emits
hookSpecificOutput.additionalContext). These tests verify:
  - The output JSON shape matches Claude Code's hook spec.
  - The injected content is non-empty and references the rule pack.
  - Non-ASCII (CJK) content survives the UTF-8 stdout pipeline on
    Windows (where Python's default stdout encoding would otherwise
    mangle it).

v0.21 — language architecture inverted: **English is the skeleton
(source of truth) and the runtime default**; Chinese is a first-class
translation reached via ``CC_ENFORCER_LANG=zh`` (``prompts/zh/*.md``).
The tests are organised by language path:
  - ``TestInjectContextDefault``  — no env var → English skeleton.
  - ``TestInjectContextEnglish``  — explicit ``en`` + unknown-lang fallback.
  - ``TestInjectContextChinese``  — ``zh`` translation (granular per-rule
    coverage; every rule's Chinese content must still be present).
"""

from __future__ import annotations

import sys
from pathlib import Path

# The sys.path.insert must precede importing _helpers, so the import
# cannot sit at module top — E402 is silenced because the path bootstrap
# is a precondition of the import, not misplaced code.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import re  # noqa: E402 -- kept after the path bootstrap for import grouping
import unittest  # noqa: E402 -- kept after the path bootstrap for import grouping

from _helpers import SCRIPTS_DIR, run_hook  # noqa: E402 -- see path-bootstrap note

INJECT = str(SCRIPTS_DIR / "inject_context.py")
PLUGIN_ROOT = SCRIPTS_DIR.parent.parent

# TestOutputCap calls build_context directly (the cap arithmetic is a pure
# function; driving it through the subprocess would only let us observe
# the final size, not which half yielded).
sys.path.insert(0, str(SCRIPTS_DIR))
import inject_context as ic  # noqa: E402 -- see path-bootstrap note


class TestInjectContextDefault(unittest.TestCase):
    """No CC_ENFORCER_LANG → the English skeleton (``prompts/*.md``).

    English is the source-of-truth 'skeleton' language (v0.21). These
    cover the JSON hook shape, the language-neutral 01-11 structural
    contract, and that the *default* (no env var) resolves to English.
    """

    def test_returns_valid_hook_output(self) -> None:
        rc, out, err = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={
                "session_id": "test-session",
                "hook_event_name": "SessionStart",
            },
        )
        self.assertEqual(rc, 0, msg=err)
        self.assertIsNotNone(out)
        self.assertIn("hookSpecificOutput", out)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("additionalContext", out["hookSpecificOutput"])

    def test_content_references_rules(self) -> None:
        _, out, _ = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={"session_id": "t", "hook_event_name": "SessionStart"},
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        # Every numbered rule must appear in the session-start injection
        # (12 since rule 12 shipped in v0.23; this list said 11 until the
        # v0.40 sweep). These tokens are language-neutral (rule numbers +
        # the rules/ path), so they hold for the English skeleton default
        # and every translation alike.
        for label in ("01", "02", "03", "04", "05", "06", "07", "08", "09",
                      "10", "11", "12", "rules/"):
            self.assertIn(label, ctx, msg=f"context missing {label!r}")

    def test_no_lang_env_var_uses_english(self) -> None:
        # v0.21 — with no CC_ENFORCER_LANG the default is now the English
        # skeleton (was Chinese pre-v0.21). Assert English content is
        # present and the Chinese-canonical headers do NOT bleed in.
        _, out, _ = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={"session_id": "t", "hook_event_name": "SessionStart"},
            # No CC_ENFORCER_LANG in env.
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Session Discipline Contract", ctx)
        self.assertIn("Verify, don't guess", ctx)
        self.assertNotIn("会话纪律合约", ctx)
        self.assertNotIn("强制注入", ctx)


class TestInjectContextEnglish(unittest.TestCase):
    """Explicit ``CC_ENFORCER_LANG=en`` + unknown-lang fallback.

    ``en`` reads the root skeleton (same files the default resolves to);
    an unrecognised code falls back to that same English skeleton.
    """

    def test_lang_en_uses_english_session_start(self) -> None:
        _, out, _ = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={"session_id": "t", "hook_event_name": "SessionStart"},
            env_overrides={"CC_ENFORCER_LANG": "en"},
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        # English skeleton keyword contract — must include the rule
        # numbers + the English disciplinary phrases.
        for needle in (
            "Session Discipline Contract",
            "Verify, don't guess",
            "Systematic, not reactive",
            "Read-before-edit",
            "think-before-write",
            # v0.39 — the four self-quiz questions, in the compact
            # phrasing the thinned contract uses. Still four distinct
            # needles: the property is that a cold start sees all four,
            # not that they are worded at paragraph length.
            "really solved?",
            "better solution?",
            "what is unverified?",
            "is the verification reasonable?",
            "Task fidelity",
            "rule 08",
            "rule 09",
            "layer (e)",
            "layer (f)",
            # v0.20 — YAML schema + tldr / layer (h) must surface too.
            "cc-enforcer:",
            "tldr",
            "layer (h)",
        ):
            self.assertIn(needle, ctx, msg=f"english session-start missing {needle!r}")
        # And critically: the Chinese headers must NOT bleed into the
        # English injection (proves we're actually reading the skeleton).
        self.assertNotIn("会话纪律合约", ctx)
        self.assertNotIn("强制注入", ctx)

    def test_lang_en_uses_english_user_prompt(self) -> None:
        _, out, _ = run_hook(
            [INJECT, "--event", "UserPromptSubmit"],
            stdin_payload={"session_id": "t", "hook_event_name": "UserPromptSubmit"},
            env_overrides={"CC_ENFORCER_LANG": "en"},
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        for needle in (
            "per-turn reminder",
            "convergence",
            "fidelity",
            "read-before-edit",
            "think-before-write",
            "systematic",
        ):
            self.assertIn(needle, ctx, msg=f"english user-prompt missing {needle!r}")

    def test_unknown_lang_falls_back_to_english(self) -> None:
        # v0.21 — English is the skeleton, so an unsupported / typo'd
        # language must fall back to English (was Chinese pre-v0.21). The
        # injection must not silently drop.
        _, out, _ = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={"session_id": "t", "hook_event_name": "SessionStart"},
            env_overrides={"CC_ENFORCER_LANG": "fr"},
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Session Discipline Contract", ctx)
        self.assertNotIn("会话纪律合约", ctx)


class TestInjectContextChinese(unittest.TestCase):
    """``CC_ENFORCER_LANG=zh`` → ``prompts/zh/*.md`` (Chinese translation).

    v0.21 — Chinese is now a first-class *translation* (was canonical).
    Every rule's Chinese content must still be present in the zh
    injection; these preserve the granular per-rule coverage under the
    zh path so the flip does not silently degrade Chinese support.
    """

    ZH = {"CC_ENFORCER_LANG": "zh"}

    def test_content_references_rule_06_convergence(self) -> None:
        # Rule 06 is the post-fix verify-and-converge rule (v0.5.0). The
        # session-start prompt must surface its 4-question self-quiz so
        # the agent sees them on every cold start.
        _, out, _ = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={"session_id": "t", "hook_event_name": "SessionStart"},
            env_overrides=self.ZH,
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        # The 4 self-questions phrased in Chinese (matching zh/session-start.md):
        for needle in (
            "验证收敛",
            "重触发原症状",
            "是不是真的解决了问题",
            "有没有更好的解决方法",
            "哪些没验",
            "验证是否合理",
        ):
            self.assertIn(needle, ctx, msg=f"session-start prompt missing {needle!r}")

    def test_user_prompt_includes_convergence_check(self) -> None:
        # The per-turn reminder should also nudge the agent toward
        # convergence checks before declaring done.
        _, out, _ = run_hook(
            [INJECT, "--event", "UserPromptSubmit"],
            stdin_payload={"session_id": "t", "hook_event_name": "UserPromptSubmit"},
            env_overrides=self.ZH,
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("收敛", ctx, msg="user-prompt missing convergence reminder")

    def test_content_references_rule_07_fidelity(self) -> None:
        # Rule 07 is the post-fix request-coverage / no-degrade rule
        # (v0.8.0). The session-start prompt must surface its three
        # self-questions and the "modifier word" warning.
        _, out, _ = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={"session_id": "t", "hook_event_name": "SessionStart"},
            env_overrides=self.ZH,
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        for needle in (
            "任务忠实",
            "覆盖性",
            "标准性",
            "忠实性",
            "原始请求",
        ):
            self.assertIn(needle, ctx, msg=f"session-start prompt missing {needle!r}")

    def test_user_prompt_includes_fidelity_check(self) -> None:
        # Per-turn reminder must also include rule-07 fidelity nudge.
        _, out, _ = run_hook(
            [INJECT, "--event", "UserPromptSubmit"],
            stdin_payload={"session_id": "t", "hook_event_name": "UserPromptSubmit"},
            env_overrides=self.ZH,
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("忠实", ctx, msg="user-prompt missing fidelity reminder")

    def test_content_references_rule_08_read_before_edit(self) -> None:
        # v0.11 — rule 08 (read-before-edit / think-before-write) must
        # appear in the session-start injection with both halves named.
        _, out, _ = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={"session_id": "t", "hook_event_name": "SessionStart"},
            env_overrides=self.ZH,
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        for needle in (
            "改前必读",
            "写前必想",
            "rule 08",
            # The Stop-hook layer (e) reference confirms physical-
            # enforcement disclosure in the injection.
            "layer (e)",
        ):
            self.assertIn(needle, ctx, msg=f"session-start prompt missing {needle!r}")

    def test_content_references_rule_09_systematic_modification(self) -> None:
        # v0.11 — rule 09 (systematic modification, no patch-style) must
        # appear in the session-start injection with the anti-patch
        # vocabulary and the physical-enforcement callout.
        _, out, _ = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={"session_id": "t", "hook_event_name": "SessionStart"},
            env_overrides=self.ZH,
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        for needle in (
            "系统式修改",
            "禁止打补丁",
            "rule 09",
            "layer (f)",
        ):
            self.assertIn(needle, ctx, msg=f"session-start prompt missing {needle!r}")

    def test_user_prompt_includes_rule_08_and_09_reminders(self) -> None:
        # The per-turn reminder must surface rule-08 + rule-09 nudges
        # since they govern the "during this turn" workflow.
        _, out, _ = run_hook(
            [INJECT, "--event", "UserPromptSubmit"],
            stdin_payload={"session_id": "t", "hook_event_name": "UserPromptSubmit"},
            env_overrides=self.ZH,
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        for needle in (
            "改前必读",
            "写前必想",
            "系统式",
        ):
            self.assertIn(needle, ctx, msg=f"user-prompt missing {needle!r}")

    def test_content_references_yaml_schema_and_tldr(self) -> None:
        # v0.20 — the session-start injection must teach the canonical
        # YAML reply schema and the mandatory tldr / layer (h) closing.
        _, out, _ = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={"session_id": "t", "hook_event_name": "SessionStart"},
            env_overrides=self.ZH,
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        for needle in (
            "cc-enforcer:",   # the YAML block root key
            "tldr",
            "大白话",
            "layer (h)",
        ):
            self.assertIn(needle, ctx, msg=f"session-start prompt missing {needle!r}")

    def test_user_prompt_includes_tldr_reminder(self) -> None:
        _, out, _ = run_hook(
            [INJECT, "--event", "UserPromptSubmit"],
            stdin_payload={"session_id": "t", "hook_event_name": "UserPromptSubmit"},
            env_overrides=self.ZH,
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("tldr", ctx, msg="user-prompt missing tldr reminder")
        self.assertIn("layer (h)", ctx, msg="user-prompt missing layer (h)")

    def test_content_is_utf8_intact(self) -> None:
        # Smoke test for the Windows cp936 stdout regression: the zh
        # prompt file is Chinese, and if we did not write
        # sys.stdout.buffer as UTF-8 the CJK chars would mojibake before
        # reaching us. Pinned to zh so it keeps exercising CJK now that
        # the default injection is English.
        _, out, _ = run_hook(
            [INJECT, "--event", "SessionStart"],
            stdin_payload={"session_id": "t", "hook_event_name": "SessionStart"},
            env_overrides=self.ZH,
        )
        ctx = out["hookSpecificOutput"]["additionalContext"]
        # Pick a known CJK substring from prompts/zh/session-start.md.
        self.assertIn("会话", ctx)
        self.assertIn("规则", ctx)


class TestInjectContextUserPromptSubmit(unittest.TestCase):
    def test_returns_valid_hook_output(self) -> None:
        rc, out, err = run_hook(
            [INJECT, "--event", "UserPromptSubmit"],
            stdin_payload={
                "session_id": "test-session",
                "hook_event_name": "UserPromptSubmit",
            },
        )
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(
            out["hookSpecificOutput"]["hookEventName"],
            "UserPromptSubmit",
        )
        self.assertGreater(
            len(out["hookSpecificOutput"]["additionalContext"]),
            50,
            msg="user-prompt reminder is suspiciously short",
        )


class TestOutputCap(unittest.TestCase):
    """v0.29 — the injection must never exceed the hook output cap.

    Claude Code caps hook output (additionalContext included) at 10,000
    CHARACTERS and replaces anything longer with a file path plus a short
    preview (https://code.claude.com/docs/en/hooks#json-output). The
    field failure this guards: 16 project edicts (~5.6k chars) on top of
    a 13.2k-char contract produced an 18.8k-char SessionStart injection,
    so §3 — the mandatory reply schema — sat past the preview boundary
    and went unread for a whole session. Both live injections must fit,
    and the edict block (the only unbounded part) must be what yields
    when the budget gets tight.
    """

    def _ctx(self, event: str) -> str:
        _, out, _ = run_hook(
            [INJECT, "--event", event],
            stdin_payload={"session_id": "t", "hook_event_name": event},
        )
        return out["hookSpecificOutput"]["additionalContext"]

    def test_live_injections_fit_under_the_cap(self) -> None:
        for event in ("SessionStart", "UserPromptSubmit"):
            with self.subTest(event=event):
                size = len(self._ctx(event))
                self.assertLessEqual(
                    size, ic.OUTPUT_CAP,
                    msg=f"{event} injection is {size} chars — it will be "
                        f"persisted to a file and only previewed inline",
                )

    def test_self_locating_header_leads_the_injection(self) -> None:
        # Defense in depth: if the cap is ever breached anyway, the
        # surviving preview must still say where the full text lives.
        #
        # v0.38.3 — measured against the header, not a fixed 200-character
        # slice. That slice encoded an assumption nobody stated: that the
        # install root is short. It is 23 characters here and 110 in a
        # clone under a temp path, where the filename fell outside the
        # window and this test failed on code that was working correctly.
        # A test that passes because of the maintainer's directory layout
        # is not testing the property it names.
        ctx = self._ctx("SessionStart")
        header = ctx.split("\n\n", 1)[0]
        self.assertIn("cc-enforcer root:", header)
        self.assertIn("prompts/session-start.md", header)

    def test_the_header_names_the_root_once(self) -> None:
        """The root is the header's only unbounded part — spend it once.

        It used to be printed twice, and the repeat came out of the same
        10,000-character budget the header exists to protect: a
        120-character install root cut the edict allowance from 386
        characters to 192 for nothing.
        """
        root = str(ic.PLUGIN_ROOT)
        header = self._ctx("SessionStart").split("\n\n", 1)[0]
        self.assertEqual(
            header.count(root), 1,
            f"the install root appears {header.count(root)} times in the "
            f"header; every repeat is subtracted from the edict budget",
        )

    def test_edicts_yield_before_the_contract(self) -> None:
        body = (PLUGIN_ROOT / "prompts" / "session-start.md").read_text(
            encoding="utf-8")
        edicts = "".join(
            f"\n  [E{i:02d}] must\n    " + "x" * 600 + "\n"
            for i in range(1, 201)
        )
        out = ic.build_context("session-start.md", body, edicts)
        self.assertLessEqual(len(out), ic.OUTPUT_CAP)
        self.assertIn(
            body.rstrip()[-80:], out,
            msg="the contract tail must survive; only edicts may be elided",
        )
        self.assertIn("elided to stay under", out)

    def test_a_realistic_install_keeps_a_realistic_edict_set(self) -> None:
        """The budget must leave room for the feature it is budgeting for.

        Nothing gated this, and it eroded for nine releases: the
        SessionStart contract went 9,009 -> 9,086 -> 9,448 bytes between
        v0.29 and v0.38, i.e. from 991 characters of headroom to 552.
        By v0.38.3 a real install path plus two real edicts no longer
        fit, so a headline feature silently degraded to nothing —
        measured at a 110-character root, which is what
        `…/.claude/plugins/marketplaces/<market>/<plugin>` actually costs.

        The parameters are the point, so they are named rather than
        tuned: a 120-character install root and three edicts rendered by
        the real renderer. Both are ordinary. If this fails, the contract
        has grown again and the edicts are what will be dropped.

        All four injected prompts are held to it. Until the v0.40 sweep
        only the two SessionStart contracts were, while the per-turn
        prompt had LESS headroom than either of them and was the one
        re-sent on every turn.
        """
        from lib import edicts as ed
        three = [
            ed.Edict(id=f"E{i:02d}",
                     text=f"project rule number {i} stated in one line",
                     severity="must")
            for i in range(1, 4)
        ]
        original = ic.PLUGIN_ROOT
        try:
            ic.PLUGIN_ROOT = "C:" + "\\" + "x" * 117    # 120 characters
            for lang, rel, event in (
                ("en", "session-start.md", "SessionStart"),
                ("zh", "zh/session-start.md", "SessionStart"),
                ("en", "user-prompt.md", "UserPromptSubmit"),
                ("zh", "zh/user-prompt.md", "UserPromptSubmit"),
            ):
                with self.subTest(lang=lang, event=event):
                    body = (PLUGIN_ROOT / "prompts" / rel).read_text(
                        encoding="utf-8")
                    block = "\n" + ed.render_injection(
                        three, lang=lang, chrome=(event == "SessionStart"))
                    out = ic.build_context(rel.rsplit("/", 1)[-1], body, block)
                    self.assertLessEqual(len(out), ic.OUTPUT_CAP)
                    self.assertIn(
                        "E03", out,
                        f"the {lang} {rel} no longer leaves room for three "
                        f"edicts at a 120-character install root — it is "
                        f"{len(body)} characters against a {ic.OUTPUT_CAP} cap, "
                        f"and the edicts are what gets dropped",
                    )
                    self.assertNotIn("elided", out)
        finally:
            ic.PLUGIN_ROOT = original

    def test_a_total_elision_still_reports_the_count(self) -> None:
        """The no-room branch must say every edict was dropped.

        Found by running the suite from a clone at a long path, not by
        reading the function: when the contract alone fills the budget,
        `build_context` returned header + body and said nothing. A
        session on a deeply-nested install was then governed by rules it
        had never been shown, with no way to learn that. Same defect as
        v0.34.1 (all edicts elided, notice reporting 0), one branch over.

        The root is stretched rather than the body, because the body is
        the thing budgeted to fit — the trigger in the wild is an install
        path, and stating that keeps the test honest about what it
        reproduces.
        """
        # A synthetic body sized to fill the budget, not the real prompt.
        # The branch under test is "the contract alone leaves no room";
        # pinning it to the live contract's current size means the test
        # silently stops reaching the branch every time the prompt is
        # edited, which is exactly what happened when v0.39 thinned it.
        header = ic._HEADER.format(root=ic.PLUGIN_ROOT, fname="session-start.md")
        body = "x" * (ic.OUTPUT_CAP - len(header) - len(ic._EDICTS_ELIDED) + 1)
        edicts = "".join(
            f"\n| `E{i:02d}` | must | rule number {i} |" for i in range(1, 9))
        out = ic.build_context("session-start.md", body, edicts)
        self.assertNotIn("E01", out, "premise: no edict survives this budget")
        self.assertIn(
            "8 edict(s) elided", out,
            "every edict was dropped and the injection did not say so",
        )

    def test_a_partial_elision_is_unaffected(self) -> None:
        """The twin: the branch that had room must still clip, not dump.

        Without this, the fix above could be 'always drop everything and
        report it', which would pass the assertion it was written for.
        """
        # Synthetic body again, sized to leave room for a couple of
        # edicts but not all eight — same reason as above.
        header = ic._HEADER.format(root=ic.PLUGIN_ROOT, fname="session-start.md")
        rows = [f"\n| `E{i:02d}` | must | " + "x" * 120 + " |"
                for i in range(1, 9)]
        keep = len(rows[0]) * 2
        body = "x" * (ic.OUTPUT_CAP - len(header) - len(ic._EDICTS_ELIDED) - keep)
        out = ic.build_context("session-start.md", body, "".join(rows))
        self.assertIn("E01", out, "the first edicts must still be kept")
        self.assertNotIn("E08", out, "and the last ones must be cut")
        self.assertIn("elided", out, "and the cut ones still reported")

    def _rendered_edicts(self, n: int, payload: int = 300) -> str:
        """The REAL injected shape, via the real renderer.

        The first version of these tests hand-rolled the `[Exx]` line
        shape that `manage_edicts list` PRINTS — but the injected block is
        a markdown table whose data rows start "| `<id>` |" — so the tests
        stayed green while `_clip_edicts`, keyed to the wrong shape,
        dropped every edict on the over-cap path and reported 0 cut
        (fixed v0.34.1).
        """
        from lib import edicts as edicts_lib
        eds = [
            edicts_lib.Edict(id=f"E{i:02d}", text="x" * payload,
                             severity="must")
            for i in range(1, n + 1)
        ]
        return edicts_lib.render_injection(eds, lang="en")

    def test_whole_edicts_only_never_half_of_one(self) -> None:
        body = "B" * 8000
        out = ic.build_context(
            "session-start.md", body, self._rendered_edicts(19))
        self.assertLessEqual(len(out), ic.OUTPUT_CAP)
        kept_rows = [ln for ln in out.splitlines()
                     if ic._EDICT_ENTRY.match(ln)]
        # Non-vacuity guard: the pre-v0.34.1 defect dropped EVERY edict,
        # which would sail through a loop over zero retained rows.
        self.assertTrue(
            kept_rows,
            "no edict retained at all — the boundary pattern no longer "
            "matches the rendered rows",
        )
        # Every retained row must carry its full 300-char payload: a
        # half-rendered edict still reads as a complete instruction.
        for row in kept_rows:
            self.assertIn("x" * 300, row, msg=f"truncated row: {row[:60]}")

    def test_elision_notice_reports_the_true_count(self) -> None:
        # v0.34.1 regression pin: with the old `[Exx]`-shaped boundary
        # pattern the rendered table matched nothing, so the over-cap path
        # dropped EVERY edict while the notice claimed 0 cut — an
        # unfounded claim in the output of the plugin built to block them.
        total = 19
        out = ic.build_context(
            "session-start.md", "B" * 8000, self._rendered_edicts(total))
        kept = sum(1 for ln in out.splitlines()
                   if ic._EDICT_ENTRY.match(ln))
        m = re.search(r"<!-- (\d+) edict\(s\) elided", out)
        self.assertIsNotNone(
            m, "over-cap path must emit the elision notice")
        self.assertEqual(
            kept + int(m.group(1)), total,
            "kept + reported-elided must equal the total",
        )
        self.assertGreater(int(m.group(1)), 0)

    def test_entry_pattern_is_coupled_to_the_renderer(self) -> None:
        # If render_injection ever changes its row shape, this fails
        # before production silently reverts to drop-all-report-zero.
        rendered = self._rendered_edicts(2, payload=10)
        rows = [ln for ln in rendered.splitlines()
                if ic._EDICT_ENTRY.match(ln)]
        self.assertEqual(len(rows), 2)
        # Twin: the table header / separator rows are NOT entries.
        self.assertFalse(ic._EDICT_ENTRY.match("| ID | Severity | X |"))
        self.assertFalse(ic._EDICT_ENTRY.match("|----|----------|---|"))

    def test_body_alone_over_cap_keeps_body_drops_edicts(self) -> None:
        # Negative case: nothing can be salvaged by eliding edicts, so
        # the contract is emitted whole (degraded, harness-persisted)
        # rather than silently cut mid-sentence.
        out = ic.build_context(
            "session-start.md", "H" * (ic.OUTPUT_CAP + 5000),
            self._rendered_edicts(1, payload=10),
        )
        self.assertNotIn("`E01`", out)
        self.assertIn("H" * 100, out)


class TestSyncCheckIsASchemaField(unittest.TestCase):
    """v0.31.1 — rule 12's closing obligation joined the reply schema.

    Every other closing duty (before / edits / convergence / fidelity /
    closing / tldr) has been a schema FIELD since v0.20, and the v0.20
    design is that the field name IS the Stop-hook marker. Rule 12
    arrived three releases later and its acknowledgement stayed loose
    prose the agent had to remember to write — the one obligation with
    no slot to write it in.

    Two things must hold, and neither is implied by the other:
      1. the field is present in all four injected prompts, and
      2. its name still matches a real `SYNC_MARKERS` pattern.
    Renaming the field without (2) would produce a schema that looks
    complete and satisfies nothing.
    """

    def _prompt(self, rel: str) -> str:
        return (PLUGIN_ROOT / "prompts" / rel).read_text(encoding="utf-8")

    def test_every_injected_prompt_carries_the_field(self) -> None:
        for rel, key in (
            ("session-start.md", "sync-check:"),
            ("user-prompt.md", "sync-check:"),
            ("zh/session-start.md", "同步核对:"),
            ("zh/user-prompt.md", "同步核对:"),
        ):
            with self.subTest(prompt=rel):
                self.assertIn(key, self._prompt(rel))

    def test_the_field_name_is_a_real_stop_marker(self) -> None:
        """The v0.20 contract: field names ARE the detection markers."""
        sys.path.insert(0, str(SCRIPTS_DIR))
        import stop_guard  # noqa: E402 -- after the path bootstrap above
        for line in ('  sync-check: "co-files updated"',
                     '  同步核对: "require 侧无需变更"'):
            with self.subTest(line=line):
                self.assertTrue(stop_guard._has_sync_marker(line))

    def test_a_renamed_field_would_not_satisfy_the_gate(self) -> None:
        """Twin: proves the assertion above is not vacuously true."""
        sys.path.insert(0, str(SCRIPTS_DIR))
        import stop_guard  # noqa: E402 -- after the path bootstrap above
        self.assertFalse(stop_guard._has_sync_marker('  sync-sweep: "done"'))

    def test_both_languages_still_fit_under_the_cap(self) -> None:
        """Adding a field costs characters; SessionStart had ~1k spare."""
        for lang in ("", "zh"):
            for event, rel in (("SessionStart", "session-start.md"),
                               ("UserPromptSubmit", "user-prompt.md")):
                with self.subTest(lang=lang or "en", event=event):
                    _, out, _ = run_hook(
                        [INJECT, "--event", event],
                        stdin_payload={"session_id": "t",
                                       "hook_event_name": event},
                        env_overrides={"CC_ENFORCER_LANG": lang or "en"},
                    )
                    ctx = out["hookSpecificOutput"]["additionalContext"]
                    self.assertLessEqual(len(ctx), ic.OUTPUT_CAP)
                    self.assertIn(
                        "同步核对" if lang == "zh" else "sync-check", ctx)


class TestPerTurnReminder(unittest.TestCase):
    """The per-turn injection is short, AND it still names every hard gate.

    Both halves are the contract. The reminder was cut from 7,075 to
    about 2.6k characters in the v0.40 sweep because two thirds of it
    restated the SessionStart contract and every prompt paid for it
    again. The cut is legitimate only while nothing the hooks actually
    enforce falls out of it, so the tokens asserted here are derived from
    the guards rather than typed in: a gate the reminder stops naming
    fails here, not in the field.
    """

    # Characters. The English contract that this reminder points back to
    # is ~6.8k; the reminder must stay well under half of it, or it has
    # started to become the contract again.
    CAPS = {"user-prompt.md": 2700, "zh/user-prompt.md": 2000}

    # Closed sets keyed by the guard's own identifiers, so a new pattern
    # fails the equality check below until the reminder names it.
    BASH_TOKENS = {
        "no_verify": "--no-verify",
        "no_gpg_sign": "--no-gpg-sign",
        "chmod_777": "chmod 777",
        "rebase_skip": "git rebase --skip",
        "break_system_packages": "--break-system-packages",
        "rm_rf_root": "rm -rf",
    }
    FORCE_PUSH_TOKEN = "git push --force"     # a detector, not a static pattern
    BARE_SWALLOW_TOKEN = "try/except: pass"    # _scan_bare_try_except_pass
    SCHEMA_FIELDS = {
        "user-prompt.md": ("before", "edits", "convergence", "fidelity",
                           "closing", "sync-check:", "tldr"),
        "zh/user-prompt.md": ("改前", "改中", "收敛", "忠实", "收尾",
                              "同步核对:", "tldr"),
    }
    ROLLING_PHRASE = {
        "user-prompt.md": "{n}th small edit",
        "zh/user-prompt.md": "第 {n} 次小改",
    }

    def _text(self, rel: str) -> str:
        return (PLUGIN_ROOT / "prompts" / rel).read_text(encoding="utf-8")

    @staticmethod
    def _marker_token(label: str) -> str:
        """The spelling a reader recognises, derived from read_guard's label.

        Labels read "<language>: <marker> without rationale" or
        "<language>: <marker> used to ..."; the marker may carry a `//`
        comment prefix and an optional-suffix bracket, neither of which
        the prompt needs to spell. Derived rather than written out here
        because this file is itself held to the plugin's content
        detectors (TestPluginIsSelfRewritable), and a literal copy of the
        markers is exactly what they flag.
        """
        marker = label.split(": ", 1)[1]
        marker = re.split(r" (?:without|used) ", marker, maxsplit=1)[0]
        marker = re.sub(r"^//\s*", "", marker)
        return marker.split("[", 1)[0]

    def test_per_turn_prompt_stays_short(self) -> None:
        for rel, cap in self.CAPS.items():
            with self.subTest(prompt=rel):
                size = len(self._text(rel))
                self.assertLessEqual(
                    size, cap,
                    f"{rel} is {size} characters; it is re-injected on every "
                    f"prompt, so growth here is paid on every turn",
                )

    def test_per_turn_reminder_states_every_hard_constraint(self) -> None:
        sys.path.insert(0, str(SCRIPTS_DIR))
        import bash_guard  # noqa: E402 -- after the path bootstrap above
        import read_guard  # noqa: E402 -- after the path bootstrap above
        import stop_guard  # noqa: E402 -- after the path bootstrap above
        from lib import editscale  # noqa: E402 -- after the path bootstrap above

        self.assertEqual(
            set(self.BASH_TOKENS), {p["slug"] for p in bash_guard.STATIC_PATTERNS},
            "bash_guard grew or lost a static pattern; register its token",
        )
        patch_tokens = [self._marker_token(label)
                        for label, _ in read_guard.PATCH_MARKERS]
        self.assertEqual(len(patch_tokens), 6, patch_tokens)
        hedge = re.compile(stop_guard._HEDGE_INNER, re.IGNORECASE)
        for rel, fields in self.SCHEMA_FIELDS.items():
            with self.subTest(prompt=rel):
                text = self._text(rel)
                for tok in (*self.BASH_TOKENS.values(), self.FORCE_PUSH_TOKEN,
                            *patch_tokens, self.BARE_SWALLOW_TOKEN):
                    self.assertIn(tok, text, f"{rel} no longer names {tok!r}")
                for layer in stop_guard._LAYER_IDS:
                    self.assertIn(f"({layer})", text,
                                  f"{rel} no longer names Stop layer ({layer})")
                self.assertIn(str(stop_guard.TLDR_MAX_ITEM_COLUMNS), text)
                self.assertIn(
                    self.ROLLING_PHRASE[rel].format(
                        n=read_guard.ROLLING_PATCH_THRESHOLD), text)
                self.assertIn(str(editscale.SMALL_EDIT_MAX_LINES), text)
                self.assertIn(str(editscale.SMALL_EDIT_MAX_CHARS), text)
                for field in fields:
                    self.assertIn(f"`{field}`", text,
                                  f"{rel} no longer names schema field {field!r}")
                # The sync field it names must be a live Stop marker.
                sync_field = fields[-2]
                self.assertTrue(stop_guard._has_sync_marker(
                    f"{sync_field} co-files updated"))
                # And every hedge it advertises must really be one.
                b_segment = text.split("(b)", 1)[1].split("(c)", 1)[0]
                examples = re.findall(r"`([^`]+)`", b_segment)
                self.assertGreaterEqual(len(examples), 3)
                for example in examples:
                    self.assertTrue(
                        hedge.search(example),
                        f"{rel} advertises {example!r} as a hedge; the "
                        f"detector does not match it",
                    )

    def test_edict_chrome_only_on_session_start(self) -> None:
        """The per-turn edict table drops its intro and footer sentences.

        SessionStart explained what `must` / `should` mean; repeating the
        explanation on every prompt costs ~250 characters a turn. The
        data rows are identical in both, because they are what the
        elision boundary in `_clip_edicts` is keyed to.
        """
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / ".claude" / "cc-enforcer"
            cfg.mkdir(parents=True)
            (cfg / "edicts.toml").write_text(
                '[[edicts]]\nid = "E01"\ntext = "use prisma, never mongoose"\n',
                encoding="utf-8",
            )
            ctx: dict[str, str] = {}
            for event in ("SessionStart", "UserPromptSubmit"):
                _, out, err = run_hook(
                    [INJECT, "--event", event],
                    stdin_payload={"session_id": "t", "hook_event_name": event},
                    env_overrides={"CLAUDE_PROJECT_DIR": tmp},
                )
                self.assertIsNotNone(out, err)
                ctx[event] = out["hookSpecificOutput"]["additionalContext"]
        for event, text in ctx.items():
            self.assertIn("| `E01` |", text, f"{event} lost the edict row")
        self.assertIn("hot-reloadable", ctx["SessionStart"])
        self.assertNotIn("hot-reloadable", ctx["UserPromptSubmit"])
        self.assertIn("PreToolUse DENY; the deny reason", ctx["SessionStart"])
        self.assertNotIn("PreToolUse DENY; the deny reason",
                         ctx["UserPromptSubmit"])


class _ProjectBase(unittest.TestCase):
    """A temporary project (and home, so no global edicts leak in)."""

    def setUp(self) -> None:
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.env = {"CLAUDE_PROJECT_DIR": self._tmp.name,
                    "HOME": self._tmp.name, "USERPROFILE": self._tmp.name}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_edicts(self, toml: str) -> None:
        cfg = self.root / ".claude" / "cc-enforcer"
        cfg.mkdir(parents=True, exist_ok=True)
        (cfg / "edicts.toml").write_text(toml, encoding="utf-8")

    def ctx(self, event: str, payload: dict | None = None) -> str | None:
        """The injected text, or None when the hook printed nothing."""
        rc, out, err = run_hook(
            [INJECT, "--event", event],
            stdin_payload=payload or {"session_id": "t",
                                      "hook_event_name": event},
            env_overrides=self.env,
        )
        self.assertEqual(rc, 0, err)
        return None if out is None else out["hookSpecificOutput"]["additionalContext"]


class TestEdictShortForm(_ProjectBase):
    """An edict's `short`: always the per-turn row, SessionStart's last resort.

    Every short row carries a short tag, and one legend line under the
    table says where the full text of each tag's rows is — and is true:
    the session-start contract when SessionStart delivered that row in
    full, the edicts file (path + `/cc-enforcer:edict list`) otherwise.
    The path is written once per injection, not once per row.
    """

    TEXT = ("Every HTTP call goes through src/api/client.ts, which owns "
            "retries, auth headers and the error mapping; no bare fetch.")
    SHORT = "HTTP only through src/api/client.ts."

    @staticmethod
    def _strings(lang: str = "en") -> dict:
        from lib import edicts as edicts_lib
        return edicts_lib._INJECT_STRINGS[lang]

    def _path(self) -> Path:
        return self.root / ".claude" / "cc-enforcer" / "edicts.toml"

    def _contract_tag(self) -> str:
        return self._strings()["short_tag"]

    def _file_tag(self) -> str:
        return self._strings()["short_file_tag"]

    def _file_legend(self) -> str:
        return self._strings()["legend_file"].format(path=self._path())

    def _edict(self, eid: str, text: str, short: str = "") -> str:
        out = f'[[edicts]]\nid = "{eid}"\ntext = "{text}"\n'
        return out + (f'short = "{short}"\n' if short else "")

    def test_short_delivered_in_full_gets_the_contract_tag(self) -> None:
        self.write_edicts(self._edict("E01", self.TEXT, self.SHORT))
        start = self.ctx("SessionStart")
        turn = self.ctx("UserPromptSubmit")
        self.assertIn(self.TEXT, start)
        self.assertNotIn(self.SHORT, start)
        self.assertIn(f"| {self.SHORT} {self._contract_tag()} |", turn)
        self.assertIn("> " + self._strings()["legend_contract"] + "\n", turn)
        self.assertNotIn(str(self._path()), turn,
                         "no file-tagged row, so the legend names no file")
        self.assertNotIn(self.TEXT, turn)

    def test_short_not_delivered_in_full_names_the_file(self) -> None:
        """Elided (or downgraded) at SessionStart: the tag points at the file."""
        too_long = "Never edit generated files; " + "regenerate them. " * 400
        self.write_edicts(
            self._edict("E01", too_long[:200], "")       # fills nothing
            + self._edict("E02", "x " * 2000, "")        # cannot fit, no short
            + self._edict("E03", self.TEXT, self.SHORT))  # after the cut
        start = self.ctx("SessionStart")
        turn = self.ctx("UserPromptSubmit")
        self.assertNotIn("| `E03` |", start, "fixture: E03 must be elided")
        self.assertIn("elided to stay under", start)
        self.assertIn(f"| {self.SHORT} {self._file_tag()} |", turn)
        self.assertIn("> " + self._file_legend() + "\n", turn)
        self.assertNotIn(self._strings()["legend_contract"], turn)

    def test_both_kinds_share_one_legend_and_the_path_appears_once(self) -> None:
        """Contract rows and file rows in one table: two tags, one legend,
        and the edicts file path exactly once in each injection."""
        long_text = "Never edit generated files; " + "regenerate them. " * 150
        self.write_edicts(
            self._edict("E01", self.TEXT, self.SHORT)        # kept in full
            + self._edict("E02", long_text, "Do not edit generated files."))
        start = self.ctx("SessionStart")
        turn = self.ctx("UserPromptSubmit")
        self.assertIn(self.TEXT, start, "fixture: E01 full at start")
        self.assertIn(f"| Do not edit generated files. {self._file_tag()} |",
                      start, "fixture: E02 downgraded at start")
        self.assertIn(f"| {self.SHORT} {self._contract_tag()} |", turn)
        self.assertIn(f"| Do not edit generated files. {self._file_tag()} |",
                      turn)
        s = self._strings()
        legend = ("> " + s["legend_contract"] + s["legend_join"]
                  + self._file_legend() + "\n")
        self.assertIn(legend, turn)
        for event, text in (("SessionStart", start), ("UserPromptSubmit", turn)):
            with self.subTest(event=event):
                self.assertEqual(text.count(str(self._path())), 1, text)

    def test_session_start_downgrades_before_it_drops(self) -> None:
        long_text = "Never edit generated files; " + "regenerate them. " * 150
        other = "Keep the changelog current; " + "every user-visible change. " * 40
        self.write_edicts(
            self._edict("E01", long_text, "Never edit generated files.")
            + self._edict("E02", other))
        start = self.ctx("SessionStart")
        self.assertNotIn("elided to stay under", start,
                         "downgrading E01 must make room before any drop")
        self.assertIn(f"| Never edit generated files. {self._file_tag()} |",
                      start)
        self.assertIn("> " + self._file_legend() + "\n", start)
        self.assertNotIn(long_text.strip(), start)
        self.assertIn(other.strip(), start, "a row without short stays full")
        turn = self.ctx("UserPromptSubmit")
        self.assertIn(f"| Never edit generated files. {self._file_tag()} |",
                      turn, "downgraded at start = not delivered in full")
        self.assertIn(other.strip(), turn)

    def test_rows_that_still_do_not_fit_are_elided_after_downgrading(self) -> None:
        long_text = "Never edit generated files; " + "regenerate them. " * 150
        self.write_edicts(
            self._edict("E01", long_text, "Never edit generated files.")
            + self._edict("E02", "y " * 2500))
        start = self.ctx("SessionStart")
        self.assertIn(f"| Never edit generated files. {self._file_tag()} |",
                      start)
        self.assertNotIn("| `E02` |", start)
        self.assertIn("1 edict(s) elided", start)
        self.assertIn("> " + self._file_legend() + "\n", start,
                      "the cut must keep the legend of a kept tagged row")
        from inject_context_impl import OUTPUT_CAP
        self.assertLessEqual(len(start), OUTPUT_CAP)

    def test_an_edict_without_short_is_unchanged_in_both_places(self) -> None:
        self.write_edicts(self._edict("E01", self.TEXT))
        for event in ("SessionStart", "UserPromptSubmit"):
            with self.subTest(event=event):
                ctx = self.ctx(event)
                self.assertIn(f"| {self.TEXT} |", ctx)
                self.assertNotIn(self._contract_tag(), ctx)
                self.assertNotIn(self._file_tag(), ctx)
                self.assertNotIn(str(self._path()), ctx)

    def test_render_short_ids_without_a_short_renders_text(self) -> None:
        from lib import edicts as edicts_lib
        e = edicts_lib.Edict(id="E01", text="full rule", severity="must")
        block = edicts_lib.render_injection(
            [e], lang="en", short_ids=frozenset({"E01"}))
        self.assertIn("| full rule |", block)
        self.assertFalse(edicts_lib.has_short_tag(block))

    def test_tags_and_legend_are_translated(self) -> None:
        from lib import edicts as edicts_lib
        e = edicts_lib.Edict(id="E01", text="全文", severity="must",
                             short="简写")
        zh = self._strings("zh")
        in_contract = edicts_lib.render_injection(
            [e], lang="zh", short_ids=frozenset({"E01"}),
            in_contract=frozenset({"E01"}))
        self.assertIn(f"| 简写 {zh['short_tag']} |", in_contract)
        self.assertIn("> " + zh["legend_contract"] + "\n", in_contract)
        elsewhere = edicts_lib.render_injection(
            [e], lang="zh", short_ids=frozenset({"E01"}))
        self.assertIn(f"| 简写 {zh['short_file_tag']} |", elsewhere)
        self.assertIn("/cc-enforcer:edict list", elsewhere)
        for line in elsewhere.splitlines():
            self.assertEqual(edicts_lib.is_short_legend(line),
                             line.startswith("> *（简写"), line)
        for key in ("short_tag", "short_file_tag", "legend_contract",
                    "legend_file"):
            self.assertNotEqual(zh[key], self._strings("en")[key], key)


NOTIFICATION = (
    "[SYSTEM NOTIFICATION - NOT USER INPUT]\n"
    "This is an automated background-task event, NOT a message from the "
    "user.\n\n<task-notification>\n<task-id>b1</task-id>\n"
    "<status>completed</status>\n</task-notification>"
)


def _ups(prompt: object = None, **extra: object) -> dict:
    payload: dict = {"session_id": "t", "hook_event_name": "UserPromptSubmit"}
    if prompt is not None:
        payload["prompt"] = prompt
    payload.update(extra)
    return payload


class TestNotificationsGetNoReminder(_ProjectBase):
    """A prompt the harness submits for a background task gets nothing."""

    def test_notification_prompts_inject_nothing(self) -> None:
        for label, prompt in [
            ("system frame", NOTIFICATION),
            ("bare element", "<task-notification>\n<task-id>b1</task-id>\n"
                             "</task-notification>"),
            ("leading whitespace", "\n  " + NOTIFICATION),
        ]:
            with self.subTest(case=label):
                self.assertIsNone(self.ctx("UserPromptSubmit", _ups(prompt)))

    def test_structural_origin_decides_first(self) -> None:
        self.assertIsNone(self.ctx("UserPromptSubmit", _ups(
            "build finished", origin={"kind": "task-notification"})))
        # "human" is the person even when the text looks like a notice.
        self.assertIsNotNone(self.ctx("UserPromptSubmit", _ups(
            NOTIFICATION, origin={"kind": "human"})))

    def test_a_person_quoting_the_markers_still_gets_the_reminder(self) -> None:
        for prompt in (
            "Why did I get '[SYSTEM NOTIFICATION - NOT USER INPUT]' here?",
            "explain this: <task-notification><task-id>x</task-id>",
        ):
            with self.subTest(prompt=prompt):
                ctx = self.ctx("UserPromptSubmit", _ups(prompt))
                self.assertIsNotNone(ctx)
                self.assertIn("cc-enforcer root:", ctx)

    def test_an_unreadable_shape_gets_the_reminder(self) -> None:
        for label, payload in [
            ("no prompt", _ups()),
            ("prompt is a list", _ups([{"type": "text", "text": NOTIFICATION}])),
            ("origin kind not a string", _ups("hello", origin={"kind": 7})),
        ]:
            with self.subTest(case=label):
                self.assertIsNotNone(self.ctx("UserPromptSubmit", payload))

    def test_session_start_is_never_skipped(self) -> None:
        self.assertIsNotNone(self.ctx("SessionStart", {
            "session_id": "t", "hook_event_name": "SessionStart",
            "prompt": NOTIFICATION}))


class TestOneReminderPerModelRequest(_ProjectBase):
    """Several prompts delivered between two model calls get one reminder.

    The harness runs UserPromptSubmit once per queued prompt and sends all
    of their outputs in the next request; without this the reminder and
    the edict table arrived two to six times in one message.
    """

    @staticmethod
    def _stamp(seconds_ago: float = 0.0) -> str:
        from datetime import datetime, timedelta, timezone
        when = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
        return when.isoformat().replace("+00:00", "Z")

    def _injection(self, seconds_ago: float = 0.0,
                   content: str = "<!-- cc-enforcer root: /x -->\nreminder",
                   ) -> dict:
        return {"type": "attachment", "timestamp": self._stamp(seconds_ago),
                "attachment": {"type": "hook_additional_context",
                               "hookEvent": "UserPromptSubmit",
                               "content": [content]}}

    def _transcript(self, *records: dict) -> str:
        import json
        path = self.root / "transcript.jsonl"
        path.write_text(
            "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        return str(path)

    ASSISTANT = {"type": "assistant", "message": {"content": "done"}}
    USER = {"type": "user", "message": {"content": "next"}}

    def _turn(self, transcript: str) -> str | None:
        return self.ctx("UserPromptSubmit",
                        _ups("go on", transcript_path=transcript))

    def test_second_prompt_in_the_same_request_gets_nothing(self) -> None:
        path = self._transcript(self.ASSISTANT, self.USER, self._injection(),
                                self.USER)
        self.assertIsNone(self._turn(path))

    def test_a_model_reply_since_then_means_a_new_request(self) -> None:
        path = self._transcript(self.USER, self._injection(), self.ASSISTANT,
                                self.USER)
        self.assertIsNotNone(self._turn(path))

    def test_an_old_injection_without_a_reply_does_not_count(self) -> None:
        # A prompt a hook blocked leaves an injection and no reply; the
        # person's next prompt, minutes later, keeps its reminder.
        path = self._transcript(self.ASSISTANT, self._injection(600),
                                self.USER)
        self.assertIsNotNone(self._turn(path))

    def test_another_hooks_injection_does_not_count(self) -> None:
        path = self._transcript(self.ASSISTANT, self._injection(
            content="<cc-memory-recall>3 memories</cc-memory-recall>"))
        self.assertIsNotNone(self._turn(path))

    def test_no_or_missing_transcript_injects(self) -> None:
        self.assertIsNotNone(self._turn(str(self.root / "absent.jsonl")))
        self.assertIsNotNone(self.ctx("UserPromptSubmit", _ups("hi")))

    def test_a_stamp_without_zone_or_unparseable_injects(self) -> None:
        from datetime import datetime
        for label, stamp in [
            ("no timezone, local now", datetime.now().isoformat()),
            ("unparseable", "yesterday"),
        ]:
            with self.subTest(case=label):
                record = self._injection()
                record["timestamp"] = stamp
                path = self._transcript(self.ASSISTANT, record, self.USER)
                self.assertIsNotNone(self._turn(path))

    def test_a_transcript_path_with_a_nul_injects(self) -> None:
        # ctx() asserts exit code 0.
        self.assertIsNotNone(self.ctx("UserPromptSubmit", _ups(
            "go on", transcript_path=str(self.root / "a\x00b.jsonl"))))

    def test_the_verdict_is_found_beyond_the_first_window(self) -> None:
        big = {"type": "user", "message": {"content": "y" * (ic._TAIL_WINDOW * 2)}}
        path = self._transcript(self.ASSISTANT, self._injection(), big)
        self.assertIsNone(self._turn(path))


if __name__ == "__main__":
    unittest.main()
