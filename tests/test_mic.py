import unittest

import numpy as np

from mic import Mic, better, gone, one_channel, other_channel, pick

RS = "alsa_input.usb-Seeed_Studio_reSpeaker_XVF3800_4-Mic_Array_1-00.analog-stereo"
CAM_NAME = "alsa_input.usb-Sonix_Camera-02.analog-stereo"
BT_NAME = "bluez_input.7D_DB"
RS_IN = f"485\t{RS}\tPipeWire\ts16le 2ch 16000Hz\tSUSPENDED"
RS_MON = ("484\talsa_output.usb-Seeed_Studio_reSpeaker_XVF3800_4-Mic_Array_1-00.analog-stereo.monitor"
          "\tPipeWire\ts16le 2ch 16000Hz\tSUSPENDED")
CAM = f"62\t{CAM_NAME}\tPipeWire\ts16le 2ch 48000Hz\tRUNNING"
BT = f"90\t{BT_NAME}\tPipeWire\ts16le 1ch 16000Hz\tIDLE"


class PickTests(unittest.TestCase):
    def test_the_respeaker_is_picked_never_its_monitor(self):
        self.assertEqual(pick("\n".join([RS_MON, CAM, BT, RS_IN]), None), Mic(RS, "respeaker", "485"))
        self.assertEqual(pick("\n".join([RS_MON, CAM]), None), Mic(None, "default"))

    def test_order(self):
        self.assertEqual(pick("\n".join([CAM, BT]), None), Mic(BT_NAME, "bluetooth"))
        self.assertEqual(pick("\n".join([RS_IN, CAM]), CAM_NAME), Mic(CAM_NAME, "fixed", "62"))
        self.assertEqual(pick("\n".join([RS_IN, CAM]), "gone"), Mic(RS, "respeaker", "485"))
        self.assertEqual(pick(RS_IN, RS), Mic(RS, "respeaker", "485"))  # MIC_DEVICE naming it: still two channels
        self.assertEqual(pick("", None), Mic(None, "default"))

    def test_without_a_list_mic_device_is_taken_at_its_word(self):
        self.assertEqual(pick("", CAM_NAME), Mic(CAM_NAME, "fixed"))
        self.assertEqual(pick("", RS), Mic(RS, "respeaker"))

    def test_channels(self):
        self.assertEqual(Mic(RS, "respeaker").channels, 2)
        self.assertEqual(Mic(None, "default").channels, 1)


class BetterTests(unittest.TestCase):
    def test_better(self):
        rs, cam = Mic(RS, "respeaker", "485"), Mic(None, "default")
        self.assertIsNone(better(rs, "\n".join([RS_IN, CAM]), None))
        self.assertEqual(better(rs, CAM, None), cam)  # unplugged
        self.assertEqual(better(cam, "\n".join([RS_IN, CAM]), None), rs)  # back
        self.assertIsNone(better(cam, "\n".join([CAM, BT]), None))  # headphones turning up don't take over
        self.assertIsNone(better(rs, "", None))  # pactl failed: stay

    def test_mic_device_turning_up_takes_over(self):
        self.assertEqual(better(Mic(RS, "respeaker"), "\n".join([RS_IN, CAM]), CAM_NAME),
                         Mic(CAM_NAME, "fixed", "62"))

    def test_replugged_is_another_device_with_the_same_name(self):
        rs = pick(RS_IN, None)
        again = RS_IN.replace("485", "612")
        self.assertFalse(gone(rs, RS_IN))
        self.assertTrue(gone(rs, again))
        self.assertEqual(better(rs, again, None), Mic(RS, "respeaker", "612"))
        self.assertFalse(gone(pick("", RS), again))  # opened without a list: only the name to go by

    def test_a_headset_is_known_by_its_name(self):
        # opening it switches its profile, which makes its source anew
        self.assertFalse(gone(pick(BT, None), BT.replace("90", "95")))
        self.assertFalse(gone(pick(BT, BT_NAME), BT.replace("90", "95")))


class OneChannelTests(unittest.TestCase):
    def test_one_channel(self):
        raw = np.array([1, 2, 3, 4], dtype=np.float32).tobytes()
        self.assertEqual(one_channel(raw, 2, 0).tolist(), [1, 3])
        self.assertEqual(one_channel(raw, 2, 1).tolist(), [2, 4])
        self.assertEqual(one_channel(raw, 1, 1).tolist(), [1, 2, 3, 4])
        self.assertTrue(one_channel(raw, 1, 0).flags.writeable)

    def test_the_other_channel(self):
        raw = np.array([1, 2, 3, 4], dtype=np.float32).tobytes()
        self.assertEqual(other_channel(raw, 2, 0).tolist(), [2, 4])
        self.assertEqual(other_channel(raw, 2, 1).tolist(), [1, 3])
        self.assertIsNone(other_channel(raw, 1, 1))


if __name__ == "__main__":
    unittest.main()
