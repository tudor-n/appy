import io
import json
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import tools
from printer import (CANCEL_CODES, Event, Printer, PrintEvents, Told, detail, error_words, merge,
                     summarize)

CANCEL = 0x0300400C


def report(state, job="J1", file="dummy_gripper_v3", percent=0, left=0, error=0):
    """A full `print` object as the A1 sends it (the fields Appy reads)."""
    return {"gcode_state": state, "task_id": job, "subtask_id": job + "-sub", "subtask_name": file,
            "mc_percent": percent, "mc_remaining_time": left, "print_error": error,
            "layer_num": 3, "total_layer_num": 120, "hms": [],
            "lights_report": [{"node": "chamber_light", "mode": "off"}]}


def s(state, **kw):
    return summarize(merge({}, report(state, **kw)))


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "printer_told.json"
        self.told = Told(self.path)

    def tearDown(self):
        self._tmp.cleanup()


class SummaryTests(Base):
    def test_partial_updates_merge(self):
        f = merge({}, report("RUNNING", percent=10, left=40))
        f = merge(f, {"mc_percent": 64})
        got = summarize(f)
        self.assertEqual((got["state"], got["percent"], got["minutes_left"], got["file"]),
                         ("printing", 64, 40, "dummy_gripper_v3"))
        self.assertEqual((got["layer"], got["layers"], got["job"]), (3, 120, "J1"))

    def test_states_and_cancel(self):
        self.assertIn(CANCEL, CANCEL_CODES)
        self.assertEqual(summarize(None)["state"], "off")
        self.assertEqual(s("FAILED", error=CANCEL)["state"], "cancelled")
        self.assertEqual(s("FAILED", error=0x0C0003)["state"], "failed")
        self.assertEqual(s("WEIRD")["state"], "idle")
        for raw, state in (("IDLE", "idle"), ("PREPARE", "preparing"), ("SLICING", "preparing"),
                           ("RUNNING", "printing"), ("PAUSE", "paused"), ("FINISH", "finished")):
            self.assertEqual(s(raw)["state"], state)

    def test_off_has_the_same_keys(self):
        self.assertEqual(set(summarize(None)), set(s("IDLE")))

    def test_light(self):
        self.assertIs(s("IDLE")["light"], False)
        f = merge({}, {"lights_report": [{"node": "chamber_light", "mode": "on"}]})
        self.assertIs(summarize(f)["light"], True)
        self.assertIsNone(summarize(merge({}, {"gcode_state": "IDLE"}))["light"])

    def test_the_job_falls_back(self):
        f = merge({}, {"gcode_state": "RUNNING", "subtask_id": "S9", "subtask_name": "x"})
        self.assertEqual(summarize(f)["job"], "S9")
        self.assertEqual(summarize(merge({}, {"gcode_state": "RUNNING", "subtask_name": "x"}))["job"], "x")

    def test_a_zero_task_id_is_no_job(self):            # final review I-2: local prints
        f = merge({}, {"gcode_state": "RUNNING", "task_id": "0", "subtask_id": "0",
                       "subtask_name": "plate", "gcode_start_time": "1764950000"})
        self.assertEqual(summarize(f)["job"], "plate@1764950000")

    def test_local_prints_of_one_file_are_two_prints(self):
        ev = PrintEvents(self.told)
        ev.update(s("IDLE"))
        def local(state, start):
            return summarize(merge({}, {**report(state, job="0"), "subtask_id": "0",
                                        "gcode_start_time": start}), self.told)
        kinds = []
        for x in (local("RUNNING", "100"), local("FINISH", "100"),
                  local("RUNNING", "900"), local("FINISH", "900")):
            for e in ev.update(x):
                kinds.append(e.kind)
                self.told.add(e.job, e.kind)                   # said, as printer_news would
        self.assertEqual(kinds, ["started", "finished", "started", "finished"])

    def test_failure_reason(self):
        self.assertEqual(s("FAILED", error=0x0C0003)["error"], "the printer reports an error")
        self.assertIsNone(s("RUNNING")["error"])

    def test_news_and_asked_follow_told(self):
        f = merge({}, report("FINISH"))
        self.assertTrue(summarize(f, self.told)["news"])
        self.told.add("J1", "finished")
        self.assertFalse(summarize(f, self.told)["news"])
        self.assertFalse(summarize(f, self.told)["asked"])
        self.told.add("J1", "asked")
        self.assertTrue(summarize(f, self.told)["asked"])
        self.assertFalse(summarize(merge({}, report("RUNNING")), self.told)["news"])

    def test_error_words(self):
        self.assertIsNone(error_words(0, []))
        self.assertEqual(error_words(0x12345678, []), "the printer reports an error")


def tray(slot, kind="PLA", name="PLA Basic", color="000000FF", remain=80):
    return {"id": str(slot), "tray_type": kind, "tray_sub_brands": name, "tray_color": color,
            "remain": remain, "tray_info_idx": "GFA00", "nozzle_temp_min": "190"}


def full(**over):
    """A pushall `print` object with what detail() reads, as OpenBambuAPI documents it (the
    names, not a capture of his A1)."""
    fields = {**report("RUNNING", percent=46, left=72), "gcode_file": "Metadata/plate_1.gcode",
              "gcode_start_time": "1797770000", "nozzle_diameter": "0.4", "nozzle_temper": 219.8,
              "nozzle_target_temper": 220, "bed_temper": 64.6, "bed_target_temper": 65,
              "spd_lvl": 2,
              "ams": {"tray_now": "1", "ams": [{"id": "0", "humidity": "4", "temp": "24.1",
                                                "tray": [tray(0, "PETG", "PETG HF", "FFFFFFFF"), tray(1)]}]},
              "vt_tray": {"id": "254", "tray_type": "", "tray_color": "00000000"}}
    fields.update(over)
    return merge({}, fields)


class DetailTests(Base):
    def test_what_the_report_carries(self):
        self.assertEqual(detail(full()), {
            "plate": 1, "nozzle_mm": 0.4,
            "filament": {"type": "PLA", "name": "PLA Basic", "color": "#000000", "remain": 80},
            "temps": {"nozzle": 220, "nozzle_target": 220, "bed": 65, "bed_target": 65},
            "speed": "standard", "started_at": 1797770000})

    def test_off_or_unknown_is_all_none(self):
        self.assertEqual(detail(None), dict.fromkeys(detail(full())))
        self.assertEqual(detail({"gcode_state": "IDLE"}), dict.fromkeys(detail(full())))

    def test_a_partial_ams_update_keeps_the_trays(self):
        f = merge(full(), {"ams": {"tray_now": "0"}})
        self.assertEqual(detail(f)["filament"]["type"], "PETG")
        f = merge(f, {"ams": {"tray_now": "255"}})  # unloaded
        self.assertIsNone(detail(f)["filament"])

    def test_the_external_spool(self):
        # as documented, the side holder's vt_tray says remain 0: it reads no tag, so no percent
        f = merge(full(), {"ams": {"tray_now": "254"}, "vt_tray": tray(254, "PETG", "", "FF0000FF", 0)})
        self.assertEqual(detail(f)["filament"], {"type": "PETG", "name": None, "color": "#ff0000", "remain": None})
        no_ams = merge({}, {"gcode_state": "IDLE", "vt_tray": tray(254, "TPU", "", "zz")})
        self.assertEqual(detail(no_ams)["filament"], {"type": "TPU", "name": None, "color": None, "remain": None})

    def test_an_ams_spool_the_ams_cant_read(self):
        f = merge(full(), {"ams": {"ams": [{"id": "0", "tray": [tray(0), tray(1, remain=-1)]}]}})
        self.assertIsNone(detail(f)["filament"]["remain"])

    def test_vt_tray_is_replaced_whole(self):
        f = merge({}, {"gcode_state": "IDLE", "vt_tray": tray(254)})
        f = merge(f, {"vt_tray": {"id": "254"}})  # the spool was taken off
        self.assertIsNone(detail(f)["filament"])

    def test_temperatures_only_while_a_print_is_on_and_without_the_jitter(self):
        hot = detail(full(nozzle_temper=217.4, bed_temper=63.9))
        self.assertEqual(hot["temps"], {"nozzle": 215, "nozzle_target": 220, "bed": 65, "bed_target": 65})
        self.assertEqual(detail(full(nozzle_temper=216.1, bed_temper=65.8))["temps"], hot["temps"])  # same card
        for state in ("PREPARE", "PAUSE"):
            self.assertIsNotNone(detail(full(gcode_state=state))["temps"], state)
        for state in ("IDLE", "FINISH", "FAILED"):  # cooling down after a print: no changes
            self.assertIsNone(detail(full(gcode_state=state))["temps"], state)

    def test_the_plate_is_the_files_own_name(self):
        for name, plate in (("Metadata/plate_1.gcode", 1), ("plate_12.gcode", 12),
                            ("/sdcard/bracket_plate_2.gcode.3mf", None), ("/data/xplate_3.gcode", None)):
            self.assertEqual(detail(full(gcode_file=name))["plate"], plate, name)

    def test_what_isnt_there_is_none(self):
        got = detail(full(gcode_file="gripper.gcode.3mf", nozzle_diameter="", spd_lvl=9,
                          gcode_start_time="0", ams={"tray_now": "5"}))
        self.assertEqual((got["plate"], got["nozzle_mm"], got["speed"], got["started_at"]),
                         (None, None, None, None))
        self.assertIsNone(got["filament"])  # AMS 2 slot 2: no such unit
        got = detail(merge({}, {"gcode_state": "IDLE", "nozzle_temper": "x"}))
        self.assertIsNone(got["temps"])

    def test_no_slicer_settings(self):
        # layer height, walls, infill, supports, weight, the estimate and Z live in the 3MF
        self.assertEqual(set(detail(full())), {"plate", "nozzle_mm", "filament", "temps", "speed",
                                               "started_at"})


class ToldTests(Base):
    def test_told_survives_and_forgets_old_jobs(self):
        self.told.add("J1", "started")
        self.assertTrue(Told(self.path).has("J1", "started"))
        self.assertFalse(Told(self.path).has("J1", "finished"))
        for i in range(2, 32):
            self.told.add(f"J{i}", "started")
        again = Told(self.path)
        self.assertFalse(again.has("J1", "started"))      # the 31st job pushed the first out
        self.assertTrue(again.has("J31", "started"))

    def test_an_unreadable_file_is_empty(self):
        self.path.write_text("{not json")
        self.assertFalse(Told(self.path).has("J1", "started"))


class EventTests(Base):
    def kinds(self, ev, *summaries):
        return [e.kind for x in summaries for e in ev.update(x)]

    def test_a_print_start_to_finish(self):
        ev = PrintEvents(self.told)
        self.assertEqual(ev.update(s("IDLE")), [])                       # the baseline
        self.assertEqual(self.kinds(ev, s("PREPARE"), s("RUNNING"), s("PAUSE"), s("RUNNING"),
                                    s("FINISH")), ["started", "paused", "finished"])

    def test_the_events_carry_the_facts(self):
        ev = PrintEvents(self.told)
        ev.update(s("IDLE"))
        started = ev.update(s("RUNNING", left=134))[0]
        self.assertEqual(started, Event("started", "J1", "dummy_gripper_v3", 134, None))
        failed = ev.update(s("FAILED", error=0x0C0003))[0]
        self.assertEqual((failed.kind, failed.reason), ("failed", "the printer reports an error"))

    def test_restart_mid_print_is_no_start(self):
        self.assertEqual(PrintEvents(self.told).update(s("RUNNING")), [])

    def test_a_finish_never_seen_is_said_once(self):     # overnight, Appy off
        self.assertEqual(self.kinds(PrintEvents(self.told), s("FINISH")), ["finished"])
        self.told.add("J1", "finished")
        self.assertEqual(PrintEvents(self.told).update(s("FINISH")), [])

    def test_a_told_failure_isnt_said_again(self):
        self.told.add("J1", "failed")
        ev = PrintEvents(self.told)
        ev.update(s("RUNNING"))
        self.assertEqual(ev.update(s("FAILED", error=1)), [])

    def test_a_cancel_says_nothing(self):
        ev = PrintEvents(self.told)
        ev.update(s("IDLE"))
        self.assertEqual(self.kinds(ev, s("RUNNING"), s("FAILED", error=CANCEL)), ["started"])

    def test_power_cut_mid_print_says_nothing(self):
        ev = PrintEvents(self.told)
        ev.update(s("RUNNING"))
        self.assertEqual(self.kinds(ev, summarize(None), s("IDLE")), [])

    def test_reconnect_mid_print_is_no_new_start(self):
        ev = PrintEvents(self.told)
        ev.update(s("IDLE"))
        self.assertEqual(self.kinds(ev, s("RUNNING"), summarize(None), s("RUNNING")), ["started"])

    def test_a_told_start_isnt_said_again(self):     # Appy restarted between PREPARE and RUNNING
        self.told.add("J1", "started")
        ev = PrintEvents(self.told)
        ev.update(s("IDLE", job="J0"))
        self.assertEqual(ev.update(s("RUNNING")), [])

    def test_same_file_twice_is_two_prints(self):
        ev = PrintEvents(self.told)
        ev.update(s("IDLE"))
        got = self.kinds(ev, s("RUNNING", job="J1"), s("FINISH", job="J1"),
                         s("RUNNING", job="J2"), s("FINISH", job="J2"))
        self.assertEqual(got, ["started", "finished", "started", "finished"])

    def test_a_new_job_straight_from_finished(self):
        ev = PrintEvents(self.told)
        ev.update(s("FINISH", job="J1"))  # baseline: an untold finish
        self.assertEqual(self.kinds(ev, s("PREPARE", job="J2")), ["started"])

    def test_a_new_job_over_the_old_finish_is_no_finish(self):
        # 2026-12-19: the A1 sent the new print's id while still FINISH from the last print;
        # Appy said the new print had finished, and so stayed quiet at its real finish
        self.told.add("J1", "finished")
        ev = PrintEvents(self.told)
        ev.update(s("FINISH", job="J1"))
        got = self.kinds(ev, s("FINISH", job="J2"), s("FINISH", job="J2"), s("PREPARE", job="J2"),
                         s("RUNNING", job="J2"), s("FINISH", job="J2"))
        self.assertEqual(got, ["started", "finished"])
        self.assertFalse(self.told.has("J2", "finished"))

    def test_a_new_job_over_an_old_failure_is_no_failure(self):
        self.told.add("J1", "failed")
        ev = PrintEvents(self.told)
        ev.update(s("FAILED", job="J1", error=1))
        got = self.kinds(ev, s("FAILED", job="J2", error=1), s("RUNNING", job="J2"))
        self.assertEqual(got, ["started"])

    def test_a_finish_after_running_is_still_news_with_a_new_job(self):
        # off mid-print, back to another print's finish: that one wasn't seen, it's news
        ev = PrintEvents(self.told)
        ev.update(s("RUNNING", job="J1"))
        self.assertEqual(self.kinds(ev, summarize(None), s("FINISH", job="J2")), ["finished"])



class FakeClient:
    def __init__(self):
        self.published, self.subscribed, self.calls = [], [], []

    def connect_async(self, host, port, keepalive=60):
        self.calls.append(("connect", host, port))

    def loop_start(self):
        self.calls.append("loop_start")

    def loop_stop(self):
        self.calls.append("loop_stop")

    def disconnect(self):
        self.calls.append("disconnect")

    def subscribe(self, topic):
        self.subscribed.append(topic)

    def publish(self, topic, payload):
        self.published.append((topic, json.loads(payload)))


class PrinterTests(Base):
    def make(self, wait_s=2.0):
        self.client = FakeClient()
        self.events = []
        with redirect_stdout(io.StringIO()):
            p = Printer("192.168.0.8", "SER", "SECRET123", self.told,
                        client_factory=lambda: self.client, wait_s=wait_s)
            p.on_event = self.events.append
            p.start()
            p._on_connect(True)
        return p

    def test_detail_follows_the_reports_and_never_has_the_code(self):
        p = self.make()
        self.assertIsNone(p.detail()["filament"])
        p._on_report({"print": {"nozzle_diameter": "0.4"}})  # partial, before the full status
        self.assertIsNone(p.detail()["nozzle_mm"])
        p._on_report({"print": full()})
        self.assertEqual(p.detail()["filament"]["name"], "PLA Basic")
        self.assertNotIn("SECRET123", json.dumps(p.detail()))
        p._on_disconnect()
        self.assertIsNone(p.detail()["plate"])

    def test_connect_subscribes_and_asks_for_everything(self):
        self.make()
        self.assertIn(("connect", "192.168.0.8", 8883), self.client.calls)
        self.assertEqual(self.client.subscribed, ["device/SER/report"])
        self.assertEqual(self.client.published[0][0], "device/SER/request")
        self.assertEqual(self.client.published[0][1]["pushing"]["command"], "pushall")

    def test_reports_feed_the_summary_and_events(self):
        p = self.make()
        p._on_report({"print": report("IDLE")})
        p._on_report({"print": report("RUNNING", percent=5, left=90)})
        p._on_report({"print": {"mc_percent": 64}})
        self.assertEqual([e.kind for e in self.events], ["started"])
        self.assertEqual((p.summary()["state"], p.summary()["percent"]), ("printing", 64))

    def test_a_partial_update_before_the_full_status_is_no_baseline(self):
        # the printer's per-second updates can beat the answer to pushall: no state yet, no events
        p = self.make()
        p._on_report({"print": {"mc_percent": 12}})
        p._on_report({"print": report("RUNNING", percent=12)})
        self.assertEqual(self.events, [])                      # a print already running: no start

    def test_the_next_print_starting_is_no_finish(self):
        # 2026-12-19, as the A1 sent it: the new print's id and name came while still FINISH
        self.told.add("J1", "finished")
        p = self.make()
        p._on_report({"print": report("FINISH", job="J1", file="magnifier_SIZE_TEST",
                                      percent=100)})
        p._on_report({"print": {"task_id": "J2", "subtask_id": "J2-sub",
                                "subtask_name": "magnifier_plate", "mc_percent": 0}})
        self.assertFalse(p.summary()["news"])        # no corner remark says it finished either
        p._on_report({"print": {"gcode_state": "PREPARE"}})
        p._on_report({"print": {"gcode_state": "RUNNING", "mc_percent": 3}})
        p._on_report({"print": {"gcode_state": "FINISH", "mc_percent": 100}})
        self.assertEqual([(e.kind, e.job) for e in self.events],
                         [("started", "J2"), ("finished", "J2")])
        self.assertTrue(p.summary()["news"])         # the real finish is news

    def test_disconnect_is_off(self):
        p = self.make()
        p._on_report({"print": report("RUNNING")})
        with redirect_stdout(io.StringIO()) as out:
            p._on_disconnect()
            p._on_disconnect()
        self.assertEqual(p.summary()["state"], "off")
        self.assertEqual(out.getvalue().count("gone"), 1)

    def test_junk_reports_are_ignored(self):
        p = self.make()
        p._on_message(b"not json")
        p._on_report({"system": {"command": "ledctrl"}})
        p._on_report({"print": "nope"})
        self.assertEqual(p.summary()["state"], "off")          # nothing usable yet

    def test_light_sends_ledctrl_and_waits_for_the_report(self):
        p = self.make()
        p._on_report({"print": report("IDLE")})
        got = []
        t = threading.Thread(target=lambda: got.append(p.light(True)))
        t.start()
        time.sleep(0.1)
        p._on_report({"print": {"lights_report": [{"node": "chamber_light", "mode": "on"}]}})
        t.join(2)
        self.assertEqual(json.loads(got[0]), {"light": "on"})
        sent = next(m["system"] for _, m in self.client.published if "system" in m)
        self.assertEqual((sent["command"], sent["led_node"], sent["led_mode"]),
                         ("ledctrl", "chamber_light", "on"))

    def test_light_unconfirmed_is_an_error(self):
        p = self.make(wait_s=0.1)
        p._on_report({"print": report("IDLE")})
        self.assertIn("error", json.loads(p.light(True)))

    def test_tools_while_off_answer_at_once(self):
        p = self.make(wait_s=5.0)
        with redirect_stdout(io.StringIO()):
            p._on_disconnect()
        start = time.monotonic()
        light, status = json.loads(p.light(True)), json.loads(p.status_json())
        self.assertLess(time.monotonic() - start, 0.05)
        self.assertIn("off", light["error"])
        self.assertEqual(status["state"], "off")

    def test_status_json_leaves_out_the_bookkeeping(self):
        p = self.make()
        p._on_report({"print": report("RUNNING", percent=64, left=40)})
        status = json.loads(p.status_json())
        self.assertEqual((status["file"], status["percent"]), ("dummy_gripper_v3", 64))
        self.assertFalse({"job", "news", "asked"} & set(status))

    def test_only_ledctrl_and_pushall_are_ever_sent(self):
        p = self.make(wait_s=0.05)
        p._on_report({"print": report("IDLE")})
        p.light(True)
        p.light(False)
        commands = {(m.get("pushing") or m.get("system"))["command"] for _, m in self.client.published}
        self.assertLessEqual(commands, {"pushall", "ledctrl"})

    def test_connect_failure_never_prints_the_code(self):
        def broken():
            raise RuntimeError("bad password SECRET123")
        p = Printer("192.168.0.8", "SER", "SECRET123", self.told, client_factory=broken)
        with redirect_stdout(io.StringIO()) as out:
            p.start()
        self.assertIn("RuntimeError", out.getvalue())
        self.assertNotIn("SECRET123", out.getvalue())
        self.assertEqual(p.summary()["state"], "off")

    def test_schemas(self):
        names = [x["function"]["name"] for x in self.make().schemas()]
        self.assertEqual(names, ["printer_status", "printer_light"])
        light = self.make().schemas()[1]["function"]
        self.assertEqual(light["parameters"]["required"], ["on"])
        self.assertIn("not the lamp", light["description"])
        self.assertIn("never say", light["description"].lower())
        for x in self.make().schemas():
            self.assertIn(x["function"]["name"], tools.TOOL_MAP)
            self.assertNotIn("SECRET123", json.dumps(x))

    def test_from_env_needs_all_three(self):
        env = {"PRINTER_IP": "192.168.0.8", "PRINTER_SERIAL": "SER", "PRINTER_ACCESS_CODE": "SECRET123"}
        for missing in env:
            with redirect_stdout(io.StringIO()) as out:
                got = Printer.from_env({k: v for k, v in env.items() if k != missing}, data=Path(self._tmp.name))
            self.assertIsNone(got)
            self.assertIn("[printer] off", out.getvalue())
        p = Printer.from_env(env, data=Path(self._tmp.name))
        self.assertEqual((p.ip, p.serial), ("192.168.0.8", "SER"))
        p.told.add("J1", "started")
        self.assertTrue((Path(self._tmp.name) / "printer_told.json").exists())


class ToolTests(unittest.TestCase):
    def tearDown(self):
        tools.set_printer(None)

    def test_tool_functions_without_a_printer(self):
        tools.set_printer(None)
        for result in (tools.printer_status(), tools.printer_light(True)):
            self.assertIn("isn't set up", json.loads(result)["error"])

    def test_tool_functions_pass_through(self):
        class P:
            def status_json(self):
                return '{"state": "idle"}'

            def light(self, on):
                return json.dumps({"light": "on" if on else "off"})
        tools.set_printer(P())
        self.assertEqual(json.loads(tools.printer_status())["state"], "idle")
        self.assertEqual(json.loads(tools.printer_light(on=False))["light"], "off")

    def test_status_is_never_reused_from_earlier(self):
        self.assertIn("printer_status", tools.STALE_TOOLS)


if __name__ == "__main__":
    unittest.main()
