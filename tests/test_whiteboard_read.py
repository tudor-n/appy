import unittest
from datetime import date

from taste.llm import LLMError
from whiteboard import read
from whiteboard.read import markdown, note_title, read_board, sort_todos


class FakeLLM:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer, error, []

    def complete_json(self, prompt, schema, timeout=None, images=None):
        self.calls.append({"prompt": prompt, "schema": schema, "timeout": timeout, "images": images})
        if self.error:
            raise self.error
        return self.answer


class ReadBoardTests(unittest.TestCase):
    def test_the_side_call_and_a_tidy_answer(self):
        llm = FakeLLM({"is_whiteboard": True, "title": " Fifi plan ",
                       "lines": ["- order PLA", 3, "", "wrist servo"], "todos": ["order PLA", None],
                       "diagrams": [{"caption": "flow", "mermaid": "```mermaid\nflowchart LR\nA-->B\n```",
                                     "box": [100, 200, 500, 600]},
                                    {"caption": "empty", "mermaid": "  ", "box": []}],
                       "unreadable": ["a word under the box"]})
        got = read_board(llm, b"jpeg")
        call = llm.calls[0]
        self.assertEqual(call["images"], [b"jpeg"])
        self.assertEqual(call["timeout"], 60.0)
        self.assertEqual(call["schema"], read.READ_SCHEMA)
        self.assertIn("never guess", call["prompt"].lower())
        self.assertEqual(got["title"], "Fifi plan")
        self.assertEqual(got["lines"], ["- order PLA", "wrist servo"])
        self.assertEqual(got["todos"], ["order PLA"])
        self.assertEqual(got["diagrams"], [{"caption": "flow", "mermaid": "flowchart LR\nA-->B",
                                            "box": [10.0, 20.0, 50.0, 60.0], "readable": True}])
        self.assertEqual(got["unreadable"], ["a word under the box"])
        self.assertTrue(got["is_whiteboard"])

    def test_boxes_in_gemmas_thousandths_become_percent(self):
        got = read_board(FakeLLM({"diagrams": [{"mermaid": "graph TD", "box": [546, 162, 947, 803]}]}), b"j")
        self.assertEqual(got["diagrams"][0]["box"], [54.6, 16.2, 94.7, 80.3])
        got = read_board(FakeLLM({"diagrams": [{"mermaid": "graph TD", "box": [5, 5, 2000, 90]}]}), b"j")
        self.assertIsNone(got["diagrams"][0]["box"])

    def test_diagram_labels_copied_into_the_lines_are_dropped(self):
        got = read_board(FakeLLM({"lines": ["Fifi plan", "Camera", "Edge IR", "camera mount"],
                                  "diagrams": [{"caption": "c", "box": [], "mermaid":
                                                'flowchart TD\n A["Camera"] --> B[Edge IR]\n B --> C(Pi 5)'}]}), b"j")
        self.assertEqual(got["lines"], ["Fifi plan", "camera mount"])

    def test_a_checkbox_the_model_couldnt_spell(self):
        got = read_board(FakeLLM({"lines": ["\x1a solder BNO085 header", "a\x07b"]}), b"j")
        self.assertEqual(got["lines"], ["[ ] solder BNO085 header", "ab"])
        self.assertEqual(sort_todos(got["lines"], []), ["solder BNO085 header"])

    def test_missing_keys_and_a_bad_box(self):
        got = read_board(FakeLLM({"diagrams": [{"mermaid": "graph TD\nA-->B", "box": [1, 2]}]}), b"j")
        self.assertEqual(got["lines"], [])
        self.assertEqual(got["diagrams"][0]["box"], None)
        self.assertEqual(got["diagrams"][0]["caption"], "diagram")

    def test_the_model_failing_raises(self):
        with self.assertRaises(LLMError):
            read_board(FakeLLM(error=LLMError("down")), b"j")

    def test_the_schema_is_strict(self):
        schema = read.READ_SCHEMA
        self.assertEqual(set(schema["required"]), {"is_whiteboard", "title", "lines", "todos",
                                                   "diagrams", "unreadable"})
        self.assertFalse(schema["additionalProperties"])


class LocateTests(unittest.TestCase):
    def test_where_the_board_is_with_named_edges(self):
        """Live, T1: asked for [left, top, right, bottom], Gemma answered [top, left, bottom,
        right]; named edges came back right."""
        llm = FakeLLM({"is_whiteboard": True,
                       "box": {"top": 140, "left": 413, "bottom": 582, "right": 720}})
        got = read.locate_board(llm, b"jpeg")
        self.assertEqual(got, {"is_whiteboard": True, "box": [41.3, 14.0, 72.0, 58.2]})
        call = llm.calls[0]
        self.assertEqual(call["images"], [b"jpeg"])
        self.assertEqual(call["schema"], read.LOCATE_SCHEMA)
        self.assertEqual(call["timeout"], read.LOCATE_TIMEOUT_S)
        self.assertIn("whiteboard", call["prompt"])

    def test_no_board_or_a_bad_box(self):
        self.assertEqual(read.locate_board(FakeLLM({"is_whiteboard": False, "box": {
            "top": 0, "left": 0, "bottom": 0, "right": 0}}), b"j"),
            {"is_whiteboard": False, "box": None})
        for box in ({"top": 500, "left": 10, "bottom": 400, "right": 90}, {"top": 1}, [1, 2, 3, 4],
                    {"top": 10, "left": 10, "bottom": 2000, "right": 90}):
            self.assertEqual(read.locate_board(FakeLLM({"is_whiteboard": True, "box": box}), b"j"),
                             {"is_whiteboard": True, "box": None}, box)

    def test_the_model_failing_raises(self):
        with self.assertRaises(LLMError):
            read.locate_board(FakeLLM(error=LLMError("down")), b"j")


class UnreadableTests(unittest.TestCase):
    """T1 (the real board, too far to read): "[?]", "???", "[-]", and on live runs
    "[unreadable]" and "[box]" where the words were."""

    def test_a_line_of_placeholders_is_unreadable(self):
        for line in ("[?] [?] [?]", "[-] [?] [?] [?]", "???", "[unreadable] [unreadable]",
                     "not [unreadable] [unreadable]", "[unreadable] --> [box] --> [unreadable]",
                     "- [?] [?]", "[ ] ???", ""):
            self.assertTrue(read.line_unreadable(line), line)
        for line in ("Architecture [?] an", "it will not be in [unreadable]", "- [ ] order PLA",
                     "[x] done", "Fifi v2 plan", "5V"):
            self.assertFalse(read.line_unreadable(line), line)

    def test_a_diagram_of_question_marks_is_unreadable(self):
        for src in ('flowchart TD\nA["???"] --> B["???"]\nB --> C["???"]',
                    'flowchart LR\nA["[?]"] --> B[""]', 'graph TD\nA[???] --> B(???)',
                    'flowchart LR\nA["unreadable"] --> B["box"]\nB --> C["unreadable"]\nC --> D["unreadable"]',
                    'flowchart TD\nA["box"]\nB["text"]\nC["text"]\nA --> B\nB --> C'):
            self.assertTrue(read.diagram_unreadable(src), src)
        for src in ('flowchart LR\nA["Camera"] --> B["Edge IR"]', "graph TD\nA-->B",
                    'flowchart LR\nA["Camera"] --> B["???"] --> C(Pi 5)'):
            self.assertFalse(read.diagram_unreadable(src), src)

    def test_normalise_marks_unreadable_diagrams_and_tidies_placeholders(self):
        got = read.normalise({"lines": ["Plan [unreadable] in", "[illegible] [?]"], "diagrams": [
            {"caption": "a", "mermaid": 'flowchart TD\nA["???"] --> B["???"]', "box": []},
            {"caption": "b", "mermaid": 'flowchart TD\nA["Pi"] --> B["Servo"]', "box": []}]})
        self.assertEqual(got["lines"], ["Plan [?] in", "[?] [?]"])
        self.assertEqual([d["readable"] for d in got["diagrams"]], [False, True])

    def test_mostly_unreadable(self):
        t1 = {"lines": ["Architecture [?] an", "[-] [?] [?] [?]", "[?] [?] [?]", "[?] [?] [?]",
                        "[?] [?] [?]"],
              "diagrams": [{"readable": False}],
              "unreadable": ["top line: 'Architecture [?] an'", "diagram area"]}
        self.assertTrue(read.mostly_unreadable(t1, board_width=1600))
        good = {"lines": ["Fifi plan", "- order PLA", "TODO: fix [?] jitter", "deadline 18 Dec"],
                "diagrams": [{"readable": True}], "unreadable": ["one word in the TODO"]}
        self.assertFalse(read.mostly_unreadable(good, board_width=500))
        self.assertFalse(read.mostly_unreadable(good, board_width=1600))
        nothing = {"lines": [], "diagrams": [], "unreadable": []}
        self.assertFalse(read.mostly_unreadable(nothing, board_width=500))  # a blank board
        only_unreadable = {"lines": [], "diagrams": [], "unreadable": ["everything"]}
        self.assertTrue(read.mostly_unreadable(only_unreadable, board_width=1600))

    def test_a_small_board_has_a_lower_bar(self):
        """T1, one live run: a readable title, labels it made up ("router core", "switch
        fabric") and the text listed as unreadable: half of it. On a board this small in the
        picture that's the model guessing."""
        run = {"lines": ["Router Architecture for [?]"], "diagrams": [{"readable": True}],
               "unreadable": ["one word in the title", "text inside boxes and labels"]}
        self.assertTrue(read.mostly_unreadable(run, board_width=503))
        self.assertFalse(read.mostly_unreadable(run, board_width=read.SMALL_BOARD_PX))

    def test_the_thresholds_are_named(self):
        self.assertEqual(read.MOSTLY_UNREADABLE, 0.6)
        self.assertLess(read.SMALL_BOARD_UNREADABLE, read.MOSTLY_UNREADABLE)
        self.assertGreater(read.SMALL_BOARD_PX, 503)


class TodoTests(unittest.TestCase):
    def test_code_rules_and_the_model_merge(self):
        lines = ["- [ ] order PLA", "[x] done thing", "TODO: fix wrist", "To do:", "- buy tape",
                 "Notes", "fix servo TODO", "☐ ring Mia", "☑ ticked", "todo - wire LEDs"]
        got = sort_todos(lines, ["Order PLA.", "check the 5V rail", "done thing"])
        self.assertEqual(got, ["order PLA", "fix wrist", "buy tape", "fix servo", "ring Mia",
                               "wire LEDs", "check the 5V rail"])

    def test_the_model_doesnt_make_a_plain_line_a_todo(self):
        """Live, 12 Dec: it listed "- ask Mia about the 5V rail" (no box, no TODO)."""
        self.assertEqual(sort_todos(["- ask Mia about the 5V rail"], ["ask Mia about the 5V rail"]), [])

    def test_plain_lines_are_not_todos(self):
        self.assertEqual(sort_todos(["Fifi plan", "- servo: MG996R", "to do list soon"], []), [])

    def test_a_todo_section_ends_at_a_plain_line(self):
        got = sort_todos(["TODOs", "1. one", "2) two", "Ideas", "- not a todo"], [])
        self.assertEqual(got, ["one", "two"])

    def test_plain_lines_under_a_todo_heading_are_todos(self):
        for heading in ("TODO", "To do:"):
            self.assertEqual(sort_todos([heading, "order PCBs", "ask Mia about the case"],
                                        ["order PCBs", "ask Mia about the case"]),
                             ["order PCBs", "ask Mia about the case"], heading)
            self.assertEqual(sort_todos([heading, "order PCBs", "ask Mia about the case"], []),
                             ["order PCBs", "ask Mia about the case"], heading)

    def test_a_plain_todo_section_ends_at_a_blank_or_a_heading(self):
        got = sort_todos(["TODO", "order PCBs", "", "the case is blue"], [])
        self.assertEqual(got, ["order PCBs"])
        for heading in ("Notes", "Notes:", "## Ideas", "IDEAS"):
            got = sort_todos(["To do:", "order PCBs", heading, "the case is blue"], [])
            self.assertEqual(got, ["order PCBs"], heading)

    def test_a_line_marked_todo_keeps_the_models_pick(self):
        self.assertEqual(sort_todos(["Plan", "- order PCBs (todo)"], ["order PCBs"]), ["order PCBs"])
        self.assertEqual(sort_todos(["Plan", "- order PCBs (todo)"], []), ["order PCBs"])

    def test_a_plain_list_without_a_todo_heading_has_no_todos(self):
        self.assertEqual(sort_todos(["Plan", "order PCBs", "ask Mia about the case"],
                                    ["order PCBs", "ask Mia about the case"]), [])
        self.assertEqual(sort_todos(["Plan", "- order PCBs", "- ask Mia about the case"],
                                    ["order PCBs", "ask Mia about the case"]), [])


class MarkdownTests(unittest.TestCase):
    def test_the_whole_note(self):
        reading = {"title": "Fifi plan", "lines": ["Fifi plan", "- order PLA", "- wrist servo",
                                                   "ask Mia"],
                   "unreadable": ["two words under the box"]}
        diagrams = [{"caption": "power", "mermaid": "flowchart LR\nA-->B", "drawn": True},
                    {"caption": "sketch", "mermaid": "flowchart ??", "drawn": False}]
        md = markdown(reading, ["order PLA"], diagrams, date(2026, 12, 12),
                      "~/.local/share/appy/whiteboard/2026-12-12-ab12cd.jpg")
        self.assertTrue(md.startswith("# Whiteboard, 12 Dec: Fifi plan\n"))
        self.assertIn("Fifi plan\n\n- order PLA\n- wrist servo\n\nask Mia", md)
        self.assertIn("## To-dos\n\n- [ ] order PLA", md)
        self.assertIn("### power\n\n```mermaid\nflowchart LR\nA-->B\n```", md)
        self.assertIn("couldn't turn this into a diagram", md)
        self.assertIn("```\nflowchart ??\n```", md)
        self.assertIn("## Unreadable\n\n- two words under the box", md)
        self.assertIn("Photo: ~/.local/share/appy/whiteboard/2026-12-12-ab12cd.jpg", md)

    def test_an_unreadable_diagram_has_no_mermaid(self):
        diagrams = [{"caption": "architecture", "mermaid": 'flowchart TD\nA["???"] --> B["???"]',
                     "drawn": False, "unreadable": True}]
        md = markdown({"title": "t", "lines": ["Plan"], "unreadable": []}, [], diagrams,
                      date(2026, 12, 12), None)
        self.assertIn("### architecture\n\n(couldn't read this diagram; it's in the photo)", md)
        self.assertNotIn("???", md)
        self.assertNotIn("```", md)

    def test_an_empty_board(self):
        md = markdown({"title": "", "lines": [], "unreadable": []}, [], [], date(2026, 1, 3), None)
        self.assertEqual(md.splitlines()[0], "# Whiteboard, 3 Jan: untitled")
        self.assertNotIn("## To-dos", md)

    def test_note_title(self):
        self.assertEqual(note_title("Fifi plan", date(2026, 12, 12)), "Whiteboard, 12 Dec: Fifi plan")
        self.assertLessEqual(len(note_title("x" * 600, date(2026, 12, 12))), 140)


if __name__ == "__main__":
    unittest.main()
