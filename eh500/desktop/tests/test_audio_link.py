"""Use sanitized Windows property samples, without querying connected devices."""
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audio_link as link
from wasapi import Endpoint


CAPS = bytes.fromhex("00 02 ff 00 00 01 2d 00 aa 00 00")
EH = Endpoint("test.id", "耳机", "SIMGOT EH500", 2, 48000, 0)


def pcm(lo=48000, hi=48000, bits=16):
    audio = uuid.UUID("73647561-0000-0010-8000-00aa00389b71").bytes_le
    pcm_type = uuid.UUID("00000001-0000-0010-8000-00aa00389b71").bytes_le
    return (struct.pack("<4I", 88, 0, 0, 0) + audio + pcm_type + bytes(16)
            + struct.pack("<5I", 2, bits, bits, lo, hi) + bytes(4))


def ranges(*parts):
    return struct.pack("<II", 8 + sum(len(p) for p in parts), len(parts)) + b"".join(parts)


class TestLink(unittest.TestCase):
    def test_capabilities_are_not_selected_codec(self):
        self.assertEqual(link.capabilities(CAPS), ("SBC", "AAC", "LDAC"))
        self.assertEqual(link.selected_codec(b"\x02"), "AAC")
        self.assertEqual(link.selected_codec(b"\0"), "SBC")
        self.assertEqual(link.selected_codec(CAPS), "")
        for ext in ("ff 00 00 01 2d 00 aa", "ff 2d 01 00 00 aa 00"):
            self.assertEqual(link.selected_codec(bytes.fromhex(ext)), "LDAC")

    def test_unknown_or_truncated_safely_ignored(self):
        for ext in ("", "80", "ff", "ff 00 00", "ff 00 00 01 2d 00 ab", "02 00"):
            self.assertEqual(link.selected_codec(bytes.fromhex(ext)), "")
        self.assertEqual(link.capabilities(bytes.fromhex("ff 00 00 00 00 00 00 02")), ("AAC",))

    def test_driver_rate_requires_fixed_unambiguous_range(self):
        self.assertEqual(link.fixed_pcm(ranges(pcm())), (48000, 16))
        for raw in (b"", ranges(), ranges(pcm())[:-1], ranges(pcm(44100, 48000)),
                    ranges(pcm(), pcm(44100, 44100)), ranges(pcm(), pcm(bits=24)),
                    ranges(pcm()[:16] + bytes(32) + pcm()[48:])):
            self.assertEqual(link.fixed_pcm(raw), (0, 0))

    def test_disconnection_multiple_or_handsfree_clear_all_values(self):
        handsfree = Endpoint("test.id2", "Hands-Free", EH.interface, 2, 48000, 0)
        with patch("audio_link.endpoints", side_effect=[[EH], [], [handsfree], [EH, EH]]), \
                patch("audio_link._mix_rate", return_value=44100), \
                patch("audio_link._interface", return_value="test"), \
                patch("audio_link._codec_property", side_effect=[b"\x02", CAPS]), \
                patch("audio_link._driver_pcm", return_value=(48000, 16)):
            snapshot = link.read_link()
            self.assertEqual((snapshot.codec, snapshot.mix_rate, snapshot.driver_rate), ("AAC", 44100, 48000))
            for _ in range(3):
                state = link.read_link()
                self.assertEqual((state.codec, state.capabilities, state.mix_rate, state.driver_rate), ("", (), 0, 0))

    def test_cannot_infer_codec_when_property_missing(self):
        with patch("audio_link.endpoints", return_value=[EH]), \
                patch("audio_link._mix_rate", return_value=48000), \
                patch("audio_link._interface", return_value="test"), \
                patch("audio_link._codec_property", side_effect=[b"", CAPS]), \
                patch("audio_link._driver_pcm", return_value=(0, 0)):
            snapshot = link.read_link()
            self.assertIn("LDAC", snapshot.capabilities)
            self.assertEqual((snapshot.codec, snapshot.mix_rate, snapshot.driver_rate), ("", 48000, 0))


if __name__ == "__main__":
    unittest.main()
