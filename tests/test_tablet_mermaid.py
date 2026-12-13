"""Mermaid diagrams for the tablet (tablet/mermaid.py). Never runs mmdc or Chrome."""
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from taste.llm import LLMError
from tablet import mermaid
from tablet.mermaid import Diagrams, MermaidError, MermaidUnavailable, llm_fixer, render_mermaid

STDERR = """
Error: Parse error on line 2:
graph TD  Edge IR --> B
---------------^
Expecting 'SEMI', 'NEWLINE', got 'NODE_STRING'
Parser.parseError (https://mermaid-cli-intercept.invalid/x.mjs:1721:21)
    at #evaluate (file:///x/ExecutionContext.js:416:19)
"""


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.mmdc = mock.patch.object(mermaid, "mmdc_path", return_value=Path("/bin/true"))
        self.mmdc.start()
        self.addCleanup(self.mmdc.stop)

    def test_the_png_comes_back(self):
        def run(cmd, timeout):
            out = Path(cmd[cmd.index("-o") + 1])
            self.assertEqual(Path(cmd[cmd.index("-i") + 1]).read_text(), "graph TD; A-->B")
            self.assertIn("-p", cmd)
            out.write_bytes(b"PNGDATA")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.object(mermaid, "_run", side_effect=run):
            self.assertEqual(render_mermaid("graph TD; A-->B"), b"PNGDATA")

    def test_a_failure_carries_the_error_without_the_stack(self):
        with mock.patch.object(mermaid, "_run",
                               return_value=subprocess.CompletedProcess([], 1, "", STDERR)):
            with self.assertRaises(MermaidError) as caught:
                render_mermaid("graph TD\n  Edge IR --> B")
        text = str(caught.exception)
        self.assertIn("Parse error on line 2", text)
        self.assertIn("Expecting 'SEMI'", text)
        self.assertNotIn("ExecutionContext", text)
        self.assertNotIn("Parser.parseError", text)

    def test_a_timeout(self):
        with mock.patch.object(mermaid, "_run",
                               side_effect=subprocess.TimeoutExpired("mmdc", 30)):
            with self.assertRaises(MermaidError):
                render_mermaid("graph TD")

    def test_no_output_file(self):
        with mock.patch.object(mermaid, "_run",
                               return_value=subprocess.CompletedProcess([], 0, "", "")):
            with self.assertRaises(MermaidError):
                render_mermaid("graph TD")

    def test_empty_source(self):
        with self.assertRaises(MermaidError):
            render_mermaid("  ")


class NotInstalledTests(unittest.TestCase):
    def test_says_how_to_install(self):
        with mock.patch.object(mermaid, "mmdc_path", return_value=Path("/nope/mmdc")):
            with self.assertRaises(MermaidError) as caught:
                render_mermaid("graph TD")
        self.assertIn("npm ci", str(caught.exception))

    def test_the_env_names_the_binary(self):
        with mock.patch.dict("os.environ", {"APPY_MMDC": "/opt/mmdc"}):
            self.assertEqual(mermaid.mmdc_path(), Path("/opt/mmdc"))
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(mermaid.mmdc_path().parts[-3:], ("node_modules", ".bin", "mmdc"))


class DiagramsTests(unittest.TestCase):
    def test_good_the_first_time(self):
        fixes = []
        d = Diagrams(fix=lambda src, err: fixes.append(err), render=lambda src: b"PNG")
        self.assertEqual(d.draw("graph TD"), b"PNG")
        self.assertEqual(fixes, [])

    def test_one_retry_with_the_error(self):
        seen, fixes = [], []

        def render(src):
            seen.append(src)
            if src == "bad":
                raise MermaidError("Parse error on line 1")
            return b"PNG"

        def fix(src, err):
            fixes.append((src, err))
            return "good"
        self.assertEqual(Diagrams(fix=fix, render=render).draw("bad"), b"PNG")
        self.assertEqual(seen, ["bad", "good"])
        self.assertEqual(fixes, [("bad", "Parse error on line 1")])

    def test_draw_src_names_the_source_that_drew(self):
        def render(src):
            if src == "bad":
                raise MermaidError("Parse error")
            return b"PNG"
        d = Diagrams(fix=lambda s, e: "good", render=render)
        self.assertEqual(d.draw_src("bad"), (b"PNG", "good"))
        self.assertEqual(d.draw_src("fine"), (b"PNG", "fine"))
        self.assertEqual(Diagrams(fix=lambda s, e: "bad", render=render).draw_src("bad"),
                         (None, "bad"))

    def test_still_broken_gives_none(self):
        def render(src):
            raise MermaidError("nope")
        calls = []
        d = Diagrams(fix=lambda s, e: calls.append(s) or "still bad", render=render)
        self.assertIsNone(d.draw("bad"))
        self.assertEqual(calls, ["bad"])

    def test_no_fix_or_a_failed_fix(self):
        def render(src):
            raise MermaidError("nope")
        self.assertIsNone(Diagrams(fix=None, render=render).draw("bad"))
        seen = []

        def counting(src):
            seen.append(src)
            raise MermaidError("nope")
        self.assertIsNone(Diagrams(fix=lambda s, e: None, render=counting).draw("bad"))
        self.assertEqual(seen, ["bad"])

    def test_a_fix_that_raises_is_none(self):
        def render(src):
            raise MermaidError("nope")

        def fix(src, err):
            raise RuntimeError("model down")
        self.assertIsNone(Diagrams(fix=fix, render=render).draw("bad"))


class UnavailableTests(unittest.TestCase):
    """Not installed, can't start, or too slow: nothing the model could fix in the source."""

    def test_render_says_unavailable(self):
        with mock.patch.object(mermaid, "mmdc_path", return_value=Path("/nope/mmdc")):
            with self.assertRaises(MermaidUnavailable):
                render_mermaid("graph TD")
        with mock.patch.object(mermaid, "mmdc_path", return_value=Path("/bin/true")):
            for exc in (subprocess.TimeoutExpired("mmdc", 30), PermissionError("denied")):
                with mock.patch.object(mermaid, "_run", side_effect=exc):
                    with self.assertRaises(MermaidUnavailable):
                        render_mermaid("graph TD")
        self.assertTrue(issubclass(MermaidUnavailable, MermaidError))

    def test_no_fix_is_asked_for(self):
        fixes = []

        def render(src):
            raise MermaidUnavailable("drawing took longer than 30 s")
        d = Diagrams(fix=lambda s, e: fixes.append(s) or "x", render=render)
        self.assertIsNone(d.draw("graph TD"))
        self.assertEqual(fixes, [])


class BudgetTests(unittest.TestCase):
    """One show() call has SHOW_BUDGET_S for all its diagrams; the ones left when it runs out
    show as text ("couldn't draw this diagram")."""

    def setUp(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def test_diagrams_past_the_budget_are_not_drawn(self):
        seen = []

        def render(src):
            seen.append(src)
            self.now += 30
            return b"PNG"
        draw = Diagrams(render=render, clock=self.clock).drawer(45)
        self.assertEqual([draw("a"), draw("b"), draw("c")], [b"PNG", b"PNG", None])
        self.assertEqual(seen, ["a", "b"])
        # a new show() gets a new budget
        self.assertEqual(Diagrams(render=render, clock=self.clock).drawer(45)("d"), b"PNG")

    def test_the_render_timeout_is_what_is_left(self):
        timeouts = []

        def fake(src, timeout):
            timeouts.append(timeout)
            self.now += 40
            return b"PNG"
        with mock.patch.object(mermaid, "render_mermaid", side_effect=fake):
            draw = Diagrams(clock=self.clock).drawer(45)
            draw("a")
            draw("b")
        self.assertEqual(timeouts, [mermaid.RENDER_TIMEOUT_S, 5])

    def test_no_fix_without_time_for_it(self):
        fixes = []

        def render(src):
            self.now += 40
            raise MermaidError("Parse error")
        draw = Diagrams(fix=lambda s, e: fixes.append(s) or "x", render=render,
                        clock=self.clock).drawer(45)
        self.assertIsNone(draw("bad"))
        self.assertEqual(fixes, [])

    def test_show_uses_one_budget(self):
        import tempfile

        from tablet.hub import Tablet
        seen = []

        def render(src):
            seen.append(src)
            self.now += 30
            return mermaid_png()
        with tempfile.TemporaryDirectory() as tmp:
            t = Tablet(Path(tmp), diagrams=Diagrams(render=render, clock=self.clock),
                       probe=lambda url: False)
            md = "\n\n".join(f"```mermaid\ngraph TD; {x}-->B\n```" for x in "ABC")
            import json
            result = json.loads(t.show("text", md))
        self.assertEqual((result["diagrams"], result["undrawn"]), (2, 1))
        self.assertEqual(len(seen), 2)


def mermaid_png() -> bytes:
    import cv2
    import numpy as np
    return cv2.imencode(".png", np.full((20, 40, 3), 128, np.uint8))[1].tobytes()


class RunTests(unittest.TestCase):
    """mmdc past its time: SIGTERM first (puppeteer then closes the Chrome it started, which
    runs detached), SIGKILL only if it hangs on."""

    def fake_popen(self, exits_on_term: bool):
        calls = []

        class Proc:
            returncode = None

            def __init__(self, cmd, **kw):
                calls.append(("start", kw.get("env", {}).get("PUPPETEER_SKIP_DOWNLOAD")))

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def communicate(self, timeout=None):
                calls.append(("communicate", timeout))
                if self.returncode is None:
                    raise subprocess.TimeoutExpired("mmdc", timeout)
                return "", ""

            def wait(self, timeout=None):
                calls.append(("wait", timeout))
                if self.returncode is None:
                    raise subprocess.TimeoutExpired("mmdc", timeout)
                return self.returncode

            def terminate(self):
                calls.append(("terminate",))
                if exits_on_term:
                    self.returncode = -15

            def kill(self):
                calls.append(("kill",))
                self.returncode = -9
        return Proc, calls

    def test_terminate_then_wait(self):
        Proc, calls = self.fake_popen(exits_on_term=True)
        with mock.patch.object(mermaid.subprocess, "Popen", Proc):
            with self.assertRaises(subprocess.TimeoutExpired):
                mermaid._run(["mmdc"], 1.0)
        names = [c[0] for c in calls]
        self.assertIn("terminate", names)
        self.assertNotIn("kill", names)
        self.assertEqual(calls[0], ("start", "1"))

    def test_kill_when_it_hangs_on(self):
        Proc, calls = self.fake_popen(exits_on_term=False)
        with mock.patch.object(mermaid.subprocess, "Popen", Proc):
            with self.assertRaises(subprocess.TimeoutExpired):
                mermaid._run(["mmdc"], 1.0)
        names = [c[0] for c in calls]
        self.assertLess(names.index("terminate"), names.index("kill"))
        self.assertIn(("wait", mermaid.KILL_GRACE_S), calls)

    def test_a_real_quick_process(self):
        import sys
        done = mermaid._run([sys.executable, "-c", "import sys; print('hi'); sys.exit(3)"], 10)
        self.assertEqual((done.returncode, done.stdout.strip()), (3, "hi"))


class FixerTests(unittest.TestCase):
    def test_asks_the_model_with_the_error(self):
        llm = mock.Mock()
        llm.complete_json.return_value = {"mermaid": "graph TD\n  EdgeIR --> B"}
        fixed = llm_fixer(llm)("graph TD\n  Edge IR --> B", "Parse error on line 2")
        self.assertEqual(fixed, "graph TD\n  EdgeIR --> B")
        prompt, schema = llm.complete_json.call_args[0][:2]
        self.assertIn("Edge IR --> B", prompt)
        self.assertIn("Parse error on line 2", prompt)
        self.assertEqual(schema["required"], ["mermaid"])
        self.assertIsNotNone(llm.complete_json.call_args.kwargs.get("timeout"))

    def test_a_failed_call_is_none(self):
        llm = mock.Mock()
        llm.complete_json.side_effect = LLMError("down")
        self.assertIsNone(llm_fixer(llm)("x", "y"))
        llm.complete_json.side_effect = None
        llm.complete_json.return_value = {"mermaid": "  "}
        self.assertIsNone(llm_fixer(llm)("x", "y"))

    def test_strips_a_fence_the_model_added(self):
        llm = mock.Mock()
        llm.complete_json.return_value = {"mermaid": "```mermaid\ngraph TD\n```"}
        self.assertEqual(llm_fixer(llm)("x", "y"), "graph TD")


if __name__ == "__main__":
    unittest.main()
