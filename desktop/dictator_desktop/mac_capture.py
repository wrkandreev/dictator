"""macOS Core Audio capture, hosted by Dictator so permissions belong to the app."""

import ctypes as c
import json
import sys
import time
from contextlib import ExitStack
from pathlib import Path


class CaptureError(RuntimeError):
    pass


class Packet(c.Structure):
    _fields_ = [("start", c.c_uint64), ("frames", c.c_uint32), ("peak", c.c_uint32),
                ("pcm", c.c_int16 * 8192)]


def library():
    if getattr(sys, "frozen", False):
        root = Path(sys._MEIPASS)
    else:
        root = Path(__file__).resolve().parents[1] / "build" / "macos"
    lib = c.CDLL(str(root / "libDictatorAudio.dylib"))
    lib.dictator_devices.restype = c.c_char_p
    lib.dictator_clock.restype = c.c_uint64
    lib.dictator_mic_permission.argtypes = [c.c_bool]
    lib.dictator_start.argtypes = [c.c_char_p, c.POINTER(c.c_int), c.POINTER(c.c_int)]
    lib.dictator_start.restype = c.c_void_p
    lib.dictator_stop.argtypes = [c.c_void_p]
    lib.dictator_stop.restype = None
    lib.dictator_read.argtypes = [c.c_void_p, c.POINTER(Packet)]
    return lib


def devices():
    return json.loads(library().dictator_devices())


class Track:
    def __init__(self, path, rate, source, stack):
        self.source = source
        self.rate = rate
        self.file = stack.enter_context(path.open("wb"))
        self.frames = 0
        self.peak = 0
        self.has_signal = False
        self.last_packet = time.monotonic()

    def write(self, packet, origin, resume):
        # Both HAL streams use the same host clock, even at different sample rates.
        skip = max(0, round((resume - packet.start) * self.rate / 1e9))
        if skip >= packet.frames:
            return
        target = round((packet.start - origin) * self.rate / 1e9) + skip
        gap = target - self.frames
        if gap > 0 and (not self.frames or gap > self.rate // 8):
            for start in range(0, gap, self.rate):
                self.file.write(bytes(2 * min(gap - start, self.rate)))
            self.frames += gap
        elif gap < -self.rate // 8:
            skip -= gap
        if skip >= packet.frames:
            return
        size = packet.frames - skip
        self.file.write(c.string_at(c.addressof(packet) + Packet.pcm.offset + 2 * skip, 2 * size))
        self.frames += size
        self.peak = max(self.peak, round(packet.peak * 100 / 32768))
        self.has_signal |= packet.peak > 0


MIC_ACCESS = "Разрешите Dictator доступ к микрофону в настройках macOS → Конфиденциальность и безопасность → Микрофон."
SYSTEM_ACCESS = ("Проверьте разрешение для Dictator в настройках macOS → Конфиденциальность и безопасность → "
                 "Запись экрана и системного звука. После изменения разрешений перезапустите Dictator.")


def capture(directory, microphone, output, stop, pause, task, emit):
    lib = library()
    if microphone == output == "off":
        raise CaptureError("Выберите микрофон или системный звук.")
    if microphone != "off":
        permission = lib.dictator_mic_permission(True)
        while permission == 0:
            task.check()
            if stop.wait(.1):
                return ""
            permission = lib.dictator_mic_permission(False)
        if permission < 0:
            raise CaptureError(MIC_ACCESS)

    rates = [48000, 48000]
    with ExitStack() as stack:
        tracks = {}
        # Set up the system tap before opening the microphone. Waiting for
        # system audio consent must not fill a live microphone's ring buffer.
        for index, key in ((1, output), (0, microphone)):
            if key == "off":
                continue
            if stop.is_set():
                return ""
            rate, status = c.c_int(), c.c_int()
            source = lib.dictator_start(None if index else key.encode(), c.byref(rate), c.byref(status))
            if not source:
                reason = SYSTEM_ACCESS if index else "Проверьте подключение микрофона. " + MIC_ACCESS
                raise CaptureError(f"{reason} Код Core Audio {status.value}.")
            stack.callback(lib.dictator_stop, source)
            rates[index] = rate.value
            tracks[index] = Track(directory / f"{index}.pcm", rate.value, source, stack)
        (directory / "tracks.json").write_text(json.dumps(rates), encoding="utf-8")
        origin = resume = lib.dictator_clock()
        paused_at = None
        report = 0
        packet = Packet()
        emit({"recording": True})
        while not stop.is_set():
            task.check()
            now = lib.dictator_clock()
            if pause.is_set() and paused_at is None:
                paused_at = now
                report = 0
            elif not pause.is_set() and paused_at is not None:
                origin += now - paused_at
                resume = now
                paused_at = None
                report = 0
            for index, track in tracks.items():
                for _ in range(256):
                    result = lib.dictator_read(track.source, c.byref(packet))
                    if result < 0:
                        raise CaptureError("Переполнен буфер Core Audio. Запись остановлена.")
                    if not result:
                        break
                    track.last_packet = time.monotonic()
                    if paused_at is None:
                        track.write(packet, origin, resume)
                if time.monotonic() - track.last_packet > 10:
                    reason = SYSTEM_ACCESS if index else "Проверьте подключение микрофона."
                    raise CaptureError("Устройство перестало передавать звук. " + reason)
            if now >= report:
                levels = [0, 0]
                for index, track in tracks.items():
                    if paused_at is None:
                        levels[index] = track.peak
                    track.peak = 0
                emit({"elapsed": ((paused_at or now) - origin) / 1e9,
                      "paused": paused_at is not None, "levels": levels})
                report = now + 100_000_000
            stop.wait(.02)
        if 1 in tracks and not tracks[1].has_signal:
            if not any(track.frames for track in tracks.values()):
                raise CaptureError("Нет данных от Core Audio. " + SYSTEM_ACCESS)
            return "В системном звуке тишина. " + SYSTEM_ACCESS
    return ""
