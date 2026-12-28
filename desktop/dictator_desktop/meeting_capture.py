"""Audio-device worker executed by the managed Python interpreter."""

import argparse
import json
import os
import queue
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path

import numpy as np


RATE = 48_000
BLOCK = 960


def emit(**event) -> None:
    print(json.dumps(event), flush=True)


def windows_device_id(device) -> str:
    # PortAudio can reuse an index for another endpoint after a hotplug.
    return f"{device['index']}:{device['name']}"


def windows_devices(audio):
    import pyaudiowpatch as pyaudio

    try:
        api = audio.get_host_api_info_by_type(pyaudio.paWASAPI)
    except OSError:
        return {
            "microphones": [], "outputs": [],
            "default_microphone": None, "default_output": None,
        }, [], []
    microphones = [
        device for device in audio.get_device_info_generator_by_host_api(host_api_index=api["index"])
        if device["maxInputChannels"] and not device["isLoopbackDevice"]
    ]
    speakers = list(audio.get_loopback_device_info_generator())
    try:
        default_output = windows_device_id(audio.get_default_wasapi_loopback())
    except (OSError, LookupError, ValueError):
        default_output = None
    data = {
        "microphones": [[windows_device_id(d), d["name"]] for d in microphones],
        "outputs": [[windows_device_id(d), d["name"].removesuffix(" [Loopback]")] for d in speakers],
        "default_microphone": next(
            (windows_device_id(d) for d in microphones if d["index"] == api["defaultInputDevice"]), None
        ),
        "default_output": default_output,
    }
    return data, microphones, speakers


def linux_devices():
    import soundcard as audio

    audio.set_name("Dictator")
    microphones = audio.all_microphones()
    monitors = {device.id: device for device in audio.all_microphones(include_loopback=True) if device.isloopback}
    speakers = {device.id: device for device in audio.all_speakers() if f"{device.id}.monitor" in monitors}
    try:
        default_input = audio.default_microphone().id
    except (RuntimeError, IndexError):
        default_input = None
    try:
        default_output = audio.default_speaker().id
    except (RuntimeError, IndexError):
        default_output = None
    data = {
        "microphones": [[d.id, d.name] for d in microphones],
        "outputs": [[d.id, d.name] for d in speakers.values()],
        "default_microphone": default_input,
        "default_output": default_output,
    }
    return data, microphones, monitors


class Track:
    def __init__(self, path: Path, rate: int, origin: float, stack: ExitStack):
        self.rate = rate
        self.origin = origin
        self.file = stack.enter_context(path.open("wb"))
        self.frames = 0
        self.peak = 0
        self.last_packet = 0.0

    def write(self, samples: np.ndarray, when: float) -> None:
        target = max(0, round((when - self.origin) * self.rate) - len(samples))
        difference = target - self.frames
        # Preserve silence before the first packet and bridge gaps between independent device clocks.
        if difference > 0 and (self.frames == 0 or difference > self.rate // 8):
            silence = bytes(self.rate * 2)
            for start in range(0, difference, self.rate):
                self.file.write(silence[:min(self.rate, difference - start) * 2])
            self.frames += difference
        elif difference < -self.rate // 8:
            samples = samples[-difference:]
        if len(samples):
            self.file.write(samples.astype("<i2", copy=False).tobytes())
            self.frames += len(samples)
            self.peak = min(100, round(float(np.max(np.abs(samples.astype(np.int32)))) * 100 / 32768))
            self.last_packet = when


def read_controls(stop: threading.Event, blocks: queue.Queue) -> None:
    # Keep controls in order with audio blocks. EOF also stops capture if the parent exits.
    try:
        while command := os.read(sys.stdin.fileno(), 1):
            if command in (b"P", b"R"):
                blocks.put((None, command, time.monotonic()))
    finally:
        stop.set()


def capture(directory: Path, microphone: str, speaker: str) -> None:
    stop = threading.Event()
    audio_blocks = queue.Queue(maxsize=256)
    threading.Thread(target=read_controls, args=(stop, audio_blocks), daemon=True).start()
    failures: queue.SimpleQueue[str] = queue.SimpleQueue()

    with ExitStack() as stack:
        if sys.platform == "win32":
            import pyaudiowpatch as pyaudio

            audio = stack.enter_context(pyaudio.PyAudio())
            _, microphones, speakers = windows_devices(audio)
            devices = [
                next((d for d in microphones if windows_device_id(d) == microphone), None),
                next((d for d in speakers if windows_device_id(d) == speaker), None),
            ]
            if not all(devices):
                raise RuntimeError("Выбранное устройство отключилось. Обновите список устройств.")
            rates = [int(device["defaultSampleRate"]) for device in devices]
        else:
            _, microphones, monitors = linux_devices()
            devices = [next((d for d in microphones if d.id == microphone), None), monitors.get(f"{speaker}.monitor")]
            if not all(devices):
                raise RuntimeError("Выбранное устройство отключилось. Обновите список устройств.")
            rates = [RATE, RATE]

        (directory / "tracks.json").write_text(json.dumps(rates), encoding="utf-8")
        tracks = [Track(directory / f"{index}.pcm", rate, 0, stack) for index, rate in enumerate(rates)]

        def enqueue(index: int, samples, when: float) -> None:
            try:
                audio_blocks.put_nowait((index, samples, when))
            except queue.Full:
                failures.put("Буфер записи переполнен. Запись остановлена.")
                stop.set()

        streams = []
        if sys.platform == "win32":
            for index, device in enumerate(devices):
                channels = int(device["maxInputChannels"])
                rate = rates[index]

                def callback(data, frames, stream_time, status, *, track=index, count=channels, rate=rate):
                    if stop.is_set():
                        return None, pyaudio.paComplete
                    if not data:
                        return None, pyaudio.paContinue
                    now = time.monotonic()
                    elapsed = stream_time["current_time"] - stream_time["input_buffer_adc_time"]
                    if stream_time["input_buffer_adc_time"] > 0 and 0 <= elapsed <= 0.5:
                        now += frames / rate - elapsed
                    enqueue(track, np.frombuffer(data, dtype="<i2").reshape(-1, count), now)
                    return None, pyaudio.paContinue

                stream = audio.open(
                    format=pyaudio.paInt16, channels=channels, rate=rate, input=True,
                    input_device_index=device["index"], frames_per_buffer=BLOCK, stream_callback=callback, start=False,
                )
                streams.append(stream)
                stack.callback(stream.close)
            started = time.monotonic()
            for track in tracks:
                track.origin = started
            for stream in streams:
                if not stop.is_set():
                    stream.start_stream()
        else:
            opened = queue.Queue()
            start_capture = threading.Event()

            def read_pulse(index, device) -> None:
                try:
                    with device.recorder(samplerate=RATE, channels=[-1], blocksize=BLOCK * 2) as stream:
                        opened.put(True)
                        start_capture.wait()
                        while not stop.is_set():
                            frames = stream.record(numframes=BLOCK)
                            enqueue(index, (np.clip(frames, -1, 1) * 32767).astype("<i2"), time.monotonic())
                except Exception as error:
                    failures.put(str(error))
                    stop.set()
                    opened.put(False)

            for index, device in enumerate(devices):
                threading.Thread(target=read_pulse, args=(index, device), daemon=True).start()
            try:
                if not all(opened.get(timeout=8) for _ in devices):
                    raise RuntimeError(failures.get_nowait())
                started = time.monotonic()
                for track in tracks:
                    track.origin = started
            finally:
                start_capture.set()

        emit(recording=True)
        paused_at = None
        resumed_at = None
        next_report = 0.0
        while not stop.is_set() or not audio_blocks.empty():
            try:
                index, samples, when = audio_blocks.get(timeout=0.1)
            except queue.Empty:
                pass
            else:
                if index is None:
                    if samples == b"P" and paused_at is None:
                        paused_at = when
                        for track in tracks:
                            track.peak = 0
                    elif samples == b"R" and paused_at is not None:
                        # Shift both clocks equally so Track.write won't fill the pause with silence.
                        for track in tracks:
                            track.origin += when - paused_at
                        resumed_at = when
                        paused_at = None
                    next_report = 0.0
                elif paused_at is None:
                    track = tracks[index]
                    if resumed_at is not None:
                        # Drop any buffered frames that predate the resume command.
                        keep = max(0, int((when - resumed_at) * track.rate))
                        samples = samples[max(0, len(samples) - keep):]
                    if len(samples):
                        mono = samples.mean(axis=1).astype("<i2") if samples.shape[1] > 1 else samples[:, 0]
                        track.write(mono, when)
            now = time.monotonic()
            if now >= next_report:
                # The other stream can keep the queue busy after one device disconnects.
                if streams and not all(stream.is_active() for stream in streams) and not stop.is_set():
                    failures.put("Одно из звуковых устройств отключилось.")
                    stop.set()
                emit(
                    elapsed=max(0, (paused_at if paused_at is not None else now) - tracks[0].origin),
                    paused=paused_at is not None,
                    levels=[track.peak if now - track.last_packet < 0.4 else 0 for track in tracks],
                )
                next_report = now + 0.1
        if not failures.empty():
            raise RuntimeError(failures.get_nowait())


def main() -> None:
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("devices")
    recording = subcommands.add_parser("record")
    recording.add_argument("directory", type=Path)
    recording.add_argument("microphone")
    recording.add_argument("speaker")
    args = parser.parse_args()
    if args.command == "record":
        capture(args.directory, args.microphone, args.speaker)
        return
    if sys.platform == "win32":
        import pyaudiowpatch as pyaudio

        with pyaudio.PyAudio() as audio:
            devices, _, _ = windows_devices(audio)
    else:
        devices, _, _ = linux_devices()
    emit(**devices)


if __name__ == "__main__":
    main()
