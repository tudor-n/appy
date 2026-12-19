"""main.py's side of the phone: the "phone" source, "pair the phone", start and stop. main() is
one long loop with no seam to drive a turn through, so its wiring is checked in the source, as
tests/test_whiteboard_wiring.py does."""
import inspect
import re
import unittest

import main


class WiringTests(unittest.TestCase):
    def setUp(self):
        self.src = inspect.getsource(main.main)

    def has(self, part: str, where: str) -> None:  # the message names the part, not all of main
        self.assertTrue(part in where, f"{part!r} missing")

    def lacks(self, part: str, where: str) -> None:
        self.assertFalse(part in where, f"{part!r} found")

    def phone_block(self) -> str:
        start = self.src.index('if source == "phone":')
        end = self.src.index("continue", start)
        return self.src[start:end]

    def test_the_source(self):
        block = self.phone_block()
        self.has("run_phone_turn(", block)
        self.lacks("speak_aloud", block)  # run_phone_turn passes False itself
        self.has('origin="phone"', block)  # the overlay's "from the phone" bubble
        self.has("turn_started()", block)
        self.has("turn_done()", block)
        self.has("status.begin_turn(queued=False)", block)
        self.has("reply=phone.reply", block)
        # the whiteboard tool in a phone turn answers the phone, never a laptop turn
        self.has("tools.new_turn(words, result_to=(phone.results_for(turn)", block)
        # none of what a turn said at the laptop does
        for absent in ("presence.heard()", "activity.hint", "robots.", "hearing_workaround",
                       "tablet_route(", "phone_route(", "claude.route(", "speaker.wait()"):
            self.lacks(absent, block)
        # before the self-started rules and the hearing workaround
        self.assertLess(self.src.index('if source == "phone":'),
                        self.src.index("if source in SELF_STARTED:"))

    def test_pair_the_phone_comes_first(self):
        self.has("phone_route(", self.src)
        self.assertLess(self.src.index("phone_route("), self.src.index("tablet_route("))

    def test_built_started_and_stopped(self):
        self.has("phone_pkg.build(", self.src)
        self.assertLess(self.src.index("board_job = whiteboard_pkg.build("),
                        self.src.index("phone_pkg.build("))
        self.has('turn_queue.put(("phone", t))', self.src)
        self.has("if phone and not phone.start(*phone.listen):\n        phone = None", self.src)
        finally_part = self.src[self.src.rindex("finally:"):]
        self.has("phone.stop()", finally_part)

    def test_his_phone_turn_waits_like_his_others(self):
        self.assertTrue(main.self_started_waits(["phone"], None, 100.0))

    def test_no_true_speak_aloud(self):
        self.assertIsNone(re.search(r"speak_aloud\s*=\s*True", self.src))


if __name__ == "__main__":
    unittest.main()
