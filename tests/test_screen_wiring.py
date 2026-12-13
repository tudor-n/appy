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
        # within that call's hint (up to its stamp), not a fixed number of characters: other hint
        # parts (4.4's loose ends, the robots) go there too, in any order
        self.assertIn('activity.hint() if activity else ""', turn[:turn.index("stamp=")])
        self_started = src[src.index("if source in SELF_STARTED:"):src.index("HEARING-WORKAROUND(respeaker): while music")]
        self.assertNotIn("activity.hint()", self_started)

    # Review finding 7: the KWin script mustn't outlive Appy
    def test_the_watcher_is_started_and_stopped_where_the_script_cant_be_left_loaded(self):
        import main
        src = inspect.getsource(main.main)
        loop = src.index("while True:\n            source, user_input")
        guard = src.rindex("    try:\n", 0, loop)
        start = src.index("activity.start()")
        self.assertLess(guard, start)  # started inside the try its finally stops it in
        self.assertLess(start, loop)
        cleanup = src[src.index("    finally:\n        ducker.close()"):]
        self.assertLess(cleanup.index("activity.stop()"), cleanup.index("background.stop()"))

    # 4.5 PR 5: screen remarks read the watcher, with the greeting seeds' cooldown
    def test_screen_remarks_are_wired_after_the_watcher(self):
        import main
        src = inspect.getsource(main.main)
        built = src.index("activity_pkg.build(")
        wired = src.index("presence.set_screen(screen_pkg.build(activity, fresh=seeds.is_fresh, "
                          "use=seeds.use))")
        self.assertLess(built, wired)
        self.assertIn("if presence.remarks is not None:", src[wired - 200:wired])


if __name__ == "__main__":
    unittest.main()
