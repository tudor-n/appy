import unittest

from presence.turns import _duration, _part_of_day


class TurnTextTests(unittest.TestCase):
    def test_duration_words(self):
        self.assertEqual(_duration(25 * 60), "25 min")
        self.assertEqual(_duration(9 * 3600), "9 h")
        self.assertEqual(_duration(80 * 60), "1 h 20 min")

    def test_part_of_day(self):
        self.assertEqual([_part_of_day(h) for h in (8, 15, 21, 2)],
                         ["morning", "afternoon", "evening", "night"])


if __name__ == "__main__":
    unittest.main()


class YesNoteTests(unittest.TestCase):
    """A bare yes to a remark: the things its line offered, and the note that tells Appy to do them."""

    def test_what_the_line_offered(self):
        from presence.turns import offered_in
        keys = ["music", "dummy", "usb", "soldering_iron"]
        self.assertEqual(offered_in("Should I power up Dummy and the USB ports, or turn on the soldering "
                                    "iron?", keys), ["dummy", "usb", "soldering_iron"])
        self.assertEqual(offered_in("Want me to power up Dummy?", keys), ["dummy"])
        self.assertEqual(offered_in("USB ports on?", keys), ["usb"])
        self.assertEqual(offered_in("Want some tunes?", keys), ["music"])
        self.assertEqual(offered_in("Late one tonight.", keys), [])
        self.assertEqual(offered_in("Want the lights on, or should we go over today's tasks?",
                                    ["led", "music", "tasks"]), ["led", "tasks"])
        self.assertEqual(offered_in("Want the lamp, or the printer's light?",
                                    ["lamp", "printer_light"]), ["lamp", "printer_light"])

    def test_the_note_names_each_thing(self):
        from presence.turns import yes_note
        note = yes_note(["dummy", "usb", "soldering_iron"])
        self.assertTrue(note.startswith("[") and note.endswith("]"))
        self.assertIn("powering up Dummy, powering up the USB ports and", note)
        self.assertIn("turning on the soldering iron's power supply", note)
        self.assertIn("all", note)
        self.assertEqual(yes_note([]), "")

    def test_several_offers_are_one_question(self):
        from presence.turns import remark_turn
        text = remark_turn("workbench", 21, {"dummy": False, "usb": False, "soldering_iron": False})
        self.assertIn("one or more", text)
        self.assertIn("not a choice", text)


_PRINT = {"state": "printing", "file": "bracket.gcode", "percent": 40, "minutes_left": 30,
          "asked": False, "light": False}
# remark_turn's text before PR 3 pulled its facts and offers out into helpers: unchanged
GOLDEN = [
    (("desk", 15, {"led": False, "music": False, "tasks": ["Order filament"],
                   "projects": ["Fifi", "Dummy"], "usb": False}, None, True, frozenset()),
     "[presence] Tudor just settled at the coding desk; it's afternoon. Right now: the LED strip is off, no music is playing, today's tasks: Order filament. Say one short, spoken line: skip where he is: a short, warm aside instead. You can offer one or more things, only of: the LED strip (the lights), music, going over today's tasks, opening one of his projects on the desk (Fifi, Dummy); more than one as a single yes/no question for all of them (not a choice between them); no other question."),
    (("workbench", 21, {"dummy": False, "usb": False, "soldering_iron": True, "music": True}, None,
      True, frozenset({"music"})),
     "[presence] Tudor just settled at the workbench; it's evening. Right now: music is playing, Dummy is off, the USB ports are off, the soldering iron's power supply is on. Say one short, spoken line: just two to five words. You can offer one or more things, only of: powering up Dummy, powering up the USB ports; more than one as a single yes/no question for all of them (not a choice between them); no other question."),
    (("desk", 22, {"led": True, "music": False}, ("workbench", 12), True, frozenset()),
     '[presence] Tudor just settled back at the coding desk after 12 min at the workbench; it\'s evening. Right now: the LED strip is on, no music is playing. Say one short, spoken line: just two to five words; don\'t open with "back". You can offer one or more things, only of: music; more than one as a single yes/no question for all of them (not a choice between them); no other question.'),
    (("corner", 14, {"lamp": False, "music": False, "printer": _PRINT}, None, True, frozenset()),
     "[presence] Tudor just settled probably at the 3D printer (out of the cameras' view); it's afternoon. Right now: the lamp is off, no music is playing, the 3D printer is printing bracket.gcode: 40%, about 30 min left. Say one short, spoken line: tell him how it's going, in your own words. You may ask what it's for. You can offer one or more things, only of: the lamp, music, lighting up the printer; more than one as a single yes/no question for all of them (not a choice between them); no other question."),
    (("corner", 10, {"lamp": True, "printer": {**_PRINT, "state": "finished", "news": True}}, None,
      True, frozenset()),
     "[presence] Tudor just settled probably at the 3D printer (out of the cameras' view); it's morning. Right now: the lamp is on, the 3D printer finished bracket.gcode; it's waiting on the bed. Say one short, spoken line: tell him how it's going, in your own words. You can offer to note it in its desk project. You can offer one or more things, only of: lighting up the printer; more than one as a single yes/no question for all of them (not a choice between them); no other question."),
    (("workbench", 7, {}, None, False, frozenset()),
     "[presence] Tudor just settled at the workbench; it's morning. Say one short, spoken line: skip where he is: a short, warm aside instead. Make no offer, and ask no question."),
]

USB_LOCATION = "all USB ports (one switch): Dummy's tablet charger and the magnifying glass light"
THINGS = "Dummy's tablet charger and the magnifying glass light"


class RemarkGoldenTests(unittest.TestCase):
    def test_remark_turn_output_is_unchanged(self):
        import random

        from presence.turns import Angles, remark_turn
        for (place, hour, state, back, offer, skip), want in GOLDEN:
            got = remark_turn(place, hour, state, back, offer=offer,
                              angles=Angles(random.Random(5)), skip=skip)
            # the one change since (mock-main QA, 12 Dec): no name in a remark
            want = want.replace("[presence] Tudor just settled", "[presence] He just settled") \
                + " Don't call him by name."
            self.assertEqual(got, want)


class OpenerPromptTests(unittest.TestCase):
    def prompts(self):
        from presence import turns
        state = {"dummy": False, "usb": False, "soldering_iron": False, "music": False}
        yield turns.opener_turn("moment", "from his Fifi journal, 6 days ago: Completed her first "
                                "test", "desk", 15)
        for kind in ("follow_up", "idea", "memory"):
            yield turns.opener_turn(kind, "a thing", "workbench", 15)
        yield turns.room_turn("workbench", 15, state, offer=True)
        yield turns.room_turn("workbench", 15, state, offer=False)
        yield turns.room_turn("corner", 15, {"lamp": True}, offer=True)
        yield turns.event_turn("music_stopped", "desk", 15, offer_music=True)
        yield turns.event_turn("music_stopped", "desk", 15, offer_music=False)
        yield turns.event_turn("late", "desk", 23, offer_music=False, clock_text="23:40")
        yield turns.event_turn("devices_idle", "desk", 16, offer_music=False,
                               devices="Dummy and the USB ports")
        yield turns.backoff_turn()

    def test_every_new_prompt_keeps_his_name_out(self):
        for text in self.prompts():
            self.assertTrue(text.startswith("[presence] "), text)
            self.assertIn("Don't call him by name.", text)
            self.assertNotIn("Tudor", text)

    def test_the_idle_devices_line_names_the_things_not_the_strip(self):
        # QA 12 Dec: "Dummy and the USB ports on the workbench's power strip" came back as
        # "Dummy and the power strip" (6 of 6)
        from presence.turns import event_turn
        text = event_turn("devices_idle", "desk", 16, offer_music=False,
                          devices="Dummy and the USB ports")
        self.assertNotIn("power strip", text)
        self.assertIn("naming exactly those (Dummy and the USB ports)", text)
        only_usb = event_turn("devices_idle", "desk", 16, offer_music=False, devices="the USB ports")
        self.assertIn("since: the USB ports.", only_usb)
        self.assertNotIn("Dummy", only_usb)

    def test_each_kind_has_its_own_angle(self):
        from presence.turns import opener_turn
        texts = {kind: opener_turn(kind, "the thing", "desk", 15)
                 for kind in ("moment", "follow_up", "idea", "memory")}
        self.assertIn("remember when", texts["moment"])
        self.assertIn("holding up", texts["follow_up"])
        self.assertIn("what he thinks", texts["idea"])
        self.assertIn("casually", texts["memory"])
        self.assertEqual(len(set(texts.values())), 4)
        self.assertIn("The thing: the thing.", texts["idea"])
        self.assertIn("At most one question.", texts["idea"])

    def test_room_turn_reacts_to_what_is_on_and_offers(self):
        from presence.turns import room_turn
        text = room_turn("workbench", 15, {"dummy": False, "usb": False, "music": True}, offer=True)
        self.assertIn("Right now: music is playing, Dummy is off, the USB ports are off.", text)
        self.assertIn("powering up Dummy, powering up the USB ports", text)
        self.assertIn("not a choice", text)
        quiet = room_turn("workbench", 15, {"dummy": False}, offer=False)
        self.assertIn("Make no offer, and ask no question.", quiet)
        skipped = room_turn("desk", 15, {"led": False, "music": False}, offer=True,
                            skip=frozenset({"led"}))
        self.assertNotIn("LED strip (the lights)", skipped)

    def test_event_turns(self):
        from presence.turns import event_turn
        stopped = event_turn("music_stopped", "desk", 15, offer_music=True)
        self.assertIn("music stopped", stopped)
        self.assertIn("You can offer music, as one yes/no question; no other question.", stopped)
        self.assertIn("Make no offer", event_turn("music_stopped", "desk", 15, offer_music=False))
        late = event_turn("late", "workbench", 23, offer_music=False, clock_text="23:40")
        self.assertIn("23:40", late)
        self.assertIn("No offer.", late)
        self.assertNotIn("music", late)

    def test_backoff_has_no_question(self):
        from presence.turns import backoff_turn
        text = backoff_turn()
        self.assertIn("didn't answer your last two lines", text)
        self.assertIn("No question, no offer.", text)


class WorkbenchPowerOfferTests(unittest.TestCase):
    """Live 14 Dec, 13:31: "Dummy is off, the USB ports are on" still offered "powering up Dummy
    and the USB ports", and Appy asked to power up both. Each is offered only when it's off."""

    def offers(self, state):
        from presence.turns import remark_turn
        text = remark_turn("workbench", 13, state, offer=True)
        return text.split("only of: ")[1].split(";")[0] if "only of: " in text else None

    def test_dummy_off_usb_on_offers_only_dummy(self):
        from presence.turns import offer_keys, remark_turn
        text = remark_turn("workbench", 13, {"dummy": False, "usb": True}, offer=True)
        self.assertIn("Dummy is off, the USB ports are on", text)
        self.assertEqual(self.offers({"dummy": False, "usb": True}), "powering up Dummy")
        self.assertEqual(offer_keys("workbench", {"dummy": False, "usb": True}), ["dummy"])

    def test_usb_off_dummy_on_offers_only_the_usb_ports(self):
        from presence.turns import offer_keys
        self.assertEqual(self.offers({"dummy": True, "usb": False}), "powering up the USB ports")
        self.assertEqual(offer_keys("workbench", {"dummy": True, "usb": False}), ["usb"])

    def test_both_off_offers_both(self):
        from presence.turns import offer_keys
        self.assertEqual(self.offers({"dummy": False, "usb": False}),
                         "powering up Dummy, powering up the USB ports")
        self.assertEqual(offer_keys("workbench", {"dummy": False, "usb": False}), ["dummy", "usb"])

    def test_both_on_or_unknown_offers_no_power(self):
        from presence.turns import offer_keys
        self.assertIsNone(self.offers({"dummy": True, "usb": True}))
        self.assertEqual(offer_keys("workbench", {"dummy": True, "usb": True}), [])
        self.assertEqual(offer_keys("workbench", {}), [])  # the strip couldn't be read

    def test_a_yes_to_the_dummy_only_remark_powers_up_only_dummy(self):
        from presence.turns import offered_in, yes_note
        line = "Want me to power up Dummy?"
        note = yes_note(offered_in(line, ["dummy"]))
        self.assertIn("all you just offered: powering up Dummy.", note)
        self.assertNotIn("USB", note)


class UsbThingsTests(unittest.TestCase):
    def tearDown(self):
        from presence.turns import set_usb_things
        set_usb_things(None)

    def test_parses_the_strip_location(self):
        from presence.turns import usb_things
        self.assertEqual(usb_things(USB_LOCATION), THINGS)
        self.assertIsNone(usb_things("all USB-A + USB-C ports (one switch)"))
        self.assertIsNone(usb_things("all USB ports (one switch):  "))
        self.assertIsNone(usb_things(""))

    def test_the_usb_offer_names_the_things(self):
        import random

        from presence.turns import READS, Angles, remark_turn, set_usb_things

        def bench():  # the same angle each time
            return remark_turn("workbench", 15, {"dummy": False, "usb": False}, offer=True,
                               angles=Angles(random.Random(5)))
        before = bench()
        set_usb_things(THINGS)
        text = remark_turn("workbench", 15, {"dummy": False, "usb": False}, offer=True)
        self.assertIn(f"only of: powering up Dummy, powering up the USB ports ({THINGS});", text)
        only_usb = remark_turn("workbench", 15, {"dummy": True, "usb": False}, offer=True)
        self.assertIn(f"only of: powering up the USB ports ({THINGS});", only_usb)
        self.assertIn("usb", READS["desk"])
        desk = remark_turn("desk", 15, {"usb": False}, offer=True)
        self.assertIn(f"powering up the USB ports ({THINGS})", desk)
        set_usb_things(None)
        self.assertEqual(bench(), before)
        self.assertNotIn("usb", READS["desk"])

    def test_a_bare_yes_names_them(self):
        from presence.turns import offered_in, set_usb_things, yes_note
        set_usb_things(THINGS)
        self.assertIn(f"powering up the USB ports ({THINGS})", yes_note(["usb"]))
        self.assertNotIn("Dummy,", yes_note(["usb"]))
        self.assertNotIn(THINGS, yes_note(["dummy"]))
        self.assertEqual(offered_in("Want me to charge the tablet?", ["usb", "music"]), ["usb"])
        self.assertEqual(offered_in("Magnifier light on?", ["dummy", "usb"]), ["usb"])
        # the things name Dummy's tablet: that isn't an offer to power up Dummy himself
        self.assertEqual(offered_in("Want me to charge Dummy's tablet?", ["dummy", "usb"]), ["usb"])
        self.assertEqual(offered_in("Dummy and his tablet up?", ["dummy", "usb"]), ["dummy", "usb"])


class NoNameTests(unittest.TestCase):
    """Tudor, 12 Dec: "less name calling, more sir/boss". mock-main QA: remarks and break nudges
    still said "Afternoon, Tudor." in 8 of 76 live replies; they were the lines without it."""

    def test_remark_break_and_printer_lines_say_no_name(self):
        from presence import turns
        lines = [turns.remark_turn("workbench", 15, {}),
                 turns.remark_turn("desk", 15, {}, back=("workbench", 12)),
                 turns.break_turn("desk", 70, 15)]
        bye = [f for n, f in vars(turns).items() if n.startswith("bye") and callable(f)]
        lines += [text for text in (bye[0]("banter"),) if text] if bye else []
        for text in lines:
            self.assertIn("Don't call him by name.", text)
            self.assertNotIn("Tudor", text)


class ScreenPromptTests(unittest.TestCase):
    """Appy 4.5 PR 5: screen event lines and the screen opener."""

    def test_screen_turns(self):
        from presence.turns import NO_NAME, screen_turn
        facts = {"stretch": "he's been in Claude Code on appy for 1 h 35 min straight",
                 "opened": "he just opened KiCad on the laptop",
                 "back": "he's back on fifi in Claude Code, after 5 days away from it"}
        texts = {kind: screen_turn(kind, fact, "desk", 15) for kind, fact in facts.items()}
        for kind, text in texts.items():
            self.assertTrue(text.startswith("[presence] "), text)
            self.assertIn(facts[kind], text)
            self.assertIn(NO_NAME, text)
            self.assertNotIn("Tudor", text)
            self.assertIn("don't guess", text)
            self.assertIn("no offer", text.lower())
        self.assertEqual(len(set(texts.values())), 3)
        bambu = screen_turn("opened", "he just opened Bambu Studio on the laptop", "desk", 15,
                            also="the 3D printer is idle")
        self.assertIn("Also true right now: the 3D printer is idle.", bambu)

    def test_screen_opener_angle(self):
        from presence.turns import opener_turn
        text = opener_turn("screen", "Claude Code on appy, for the last 40 min", "desk", 15)
        self.assertIn("The thing: Claude Code on appy, for the last 40 min.", text)
        self.assertIn("don't guess", text)

    def test_printer_now(self):
        from presence.turns import printer_now
        self.assertIsNone(printer_now(None))
        self.assertEqual(printer_now({"state": "idle"}), "the 3D printer is idle")
        self.assertEqual(printer_now({"state": "off"}), "the 3D printer is off")
        printing = printer_now({"state": "printing", "file": "bracket", "percent": 40,
                                "minutes_left": 30})
        self.assertIn("printing bracket: 40%", printing)
        # review (4.5 PR 5): told already, or cancelled, a print may still be on the bed: not
        # "idle", only that it isn't printing; a state it doesn't know says nothing
        for state in ("finished", "failed", "cancelled"):
            self.assertEqual(printer_now({"state": state, "file": "bracket", "news": False}),
                             "the 3D printer isn't printing", state)
        self.assertIsNone(printer_now({"state": "warming"}))
