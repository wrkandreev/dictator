"""Exercise the macOS recording loop without accessing live devices or prompting for consent."""

import ctypes
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from dictator_desktop import mac_capture
from dictator_desktop.runtime import Task


class AudioInput:
    def __init__(self):
        self.open = set()
        self.now = 0
        self.last = {}
        self.permission = 1

    def dictator_mic_permission(self, request):
        return self.permission

    def dictator_clock(self):
        return self.now

    def dictator_start(self, uid, rate, error):
        rate._obj.value = 48000
        track = 1 if uid is None else 0
        self.open.add(track)
        return track + 1

    def dictator_stop(self, handle):
        self.open.remove(handle - 1)

    def dictator_read(self, handle, pointer):
        if self.last.get(handle) == self.now:
            return 0
        self.last[handle] = self.now
        p = pointer._obj
        p.start = self.now
        p.frames = 4800
        p.peak = 12000 * handle
        p.pcm[0] = p.peak
        return 1


class MacAudioTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.driver = AudioInput()
        self.enterContext(patch.object(mac_capture, "library", return_value=self.driver))

    def test_two_sources_stop_pause_and_continue(self):
        task, stop = Task(), Event()
        reports = []

        def emit(event):
            if "levels" in event:
                reports.append(event)
                if len(reports) == 1:
                    task.set_paused(True)
                if len(reports) == 3:
                    task.set_paused(False)
                if len(reports) == 5:
                    stop.set()
                self.driver.now += 100_000_000

        with patch.object(sys, "platform", "darwin"):
            warning = mac_capture.capture(self.root, "mic", "system", stop, task.capture_pause, task, emit)
        self.assertFalse(warning)
        self.assertEqual(self.driver.open, set())
        self.assertEqual([r["paused"] for r in reports], [False, True, True, False, False])
        self.assertEqual(reports[1]["elapsed"], reports[2]["elapsed"])
        self.assertEqual(reports[2]["levels"], [0, 0])
        self.assertEqual(reports[3]["levels"], [37, 73])
        self.assertEqual(json.loads((self.root / "tracks.json").read_text()), [48000, 48000])
        for track in (0, 1):
            data = (self.root / f"{track}.pcm").read_bytes()
            self.assertEqual(len(data), 4800 * 2 * 3)
            self.assertEqual(int.from_bytes(data[:2], "little"), 12000 * (track + 1))

    def test_permission_denied_creates_no_recording(self):
        self.driver.permission = -1
        with self.assertRaisesRegex(mac_capture.CaptureError, "Микрофон"):
            mac_capture.capture(self.root, "mic", "system", Event(), Event(), Task(), lambda _: None)
        self.assertFalse(self.driver.open)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_system_only_does_not_request_microphone(self):
        self.driver.permission = -1
        stop = Event()
        mac_capture.capture(self.root, "off", "system", stop, Event(), Task(),
                            lambda data: stop.set() if "elapsed" in data else None)
        self.assertFalse((self.root / "0.pcm").exists())
        self.assertEqual((self.root / "1.pcm").stat().st_size, 9600)

    def test_packet_layout_matches_native_source(self):
        self.assertEqual(mac_capture.Packet.pcm.offset, 16)
        self.assertEqual(ctypes.sizeof(mac_capture.Packet), 16 + 8192 * 2)
