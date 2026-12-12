"""Screen sight in main(): checked in the source, as tests/test_tablet_wiring.py does (main() has
no seam to drive a turn through)."""
import inspect
import unittest


class MainWiringTests(unittest.TestCase):
    def test_wiring(self):
        import main
        src = inspect.getsource(main.main)
        self.assertIn("activity_pkg.build(entries=app_index.name_for, counting=presence.is_present)", src)
        self.assertIn("activity.start()", src)
        self.assertIn("activity.stop()", src)
        self.assertIn("tools.set_look(looker)", src)
        self.assertIn("store=tablet.store if tablet else None", src)
        self.assertIn("tools.LOOK_TOOL_SCHEMAS if looker else []", src)
        self.assertIn("tools.APPS_TOOL_SCHEMAS", src)
        self.assertIn('keep_latest_tools=frozenset({"look"})', src)
        # the hint rides on Tudor's turns only, not on the ones Appy starts
        turn = src[src.index("agent.run_turn(\n                    user_input"):]
        self.assertIn('activity.hint() if activity else ""', turn[:600])
        self_started = src[src.index("if source in SELF_STARTED:"):src.index("HEARING-WORKAROUND(respeaker): while music")]
        self.assertNotIn("activity.hint()", self_started)


if __name__ == "__main__":
    unittest.main()
