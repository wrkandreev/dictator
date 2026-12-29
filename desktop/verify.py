"""Verify first launch and the installed audio and video transcription pipeline."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from threading import Event
from uuid import uuid4

from dictator_desktop.glossary import GLOSSARY_FILENAME
from dictator_desktop.history import History, flac_duration, search_terms
from dictator_desktop.runtime import MediaError, Runtime, Task


EXAMPLE = "https://huggingface.co/csukuangfj/tmp-files/resolve/main/GigaAM/example.wav"


def progress(label: str, amount: float | None) -> None:
    if amount is None:
        print(label, flush=True)


def wait_for_setup(executable: Path, runtime: Runtime) -> None:
    env = dict(os.environ, DICTATOR_DATA_DIR=str(runtime.data_dir))
    with tempfile.TemporaryFile() as logs:
        process = subprocess.Popen([str(executable)], env=env, stdout=logs, stderr=logs)
        try:
            deadline = time.monotonic() + 8 * 60
            while not runtime.marker.is_file():
                if runtime.setup_error.is_file():
                    raise RuntimeError(runtime.setup_error.read_text(encoding="utf-8"))
                if process.poll() is not None:
                    raise RuntimeError("Dictator exited before first-run setup completed.")
                if time.monotonic() >= deadline:
                    raise RuntimeError("First-run setup timed out.")
                time.sleep(1)
        except Exception:
            logs.seek(0)
            print(logs.read().decode("utf-8", errors="replace"), file=sys.stderr)
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def main(executable: Path) -> None:
    with tempfile.TemporaryDirectory() as directory:
        data_dir = Path(directory)
        runtime = Runtime(data_dir)
        wait_for_setup(executable.resolve(strict=True), runtime)
        history = History(data_dir)
        task = Task()
        runtime.prepare(task, progress)

        sample = data_dir / "speech.wav"
        video = data_dir / "Проверка с пробелами.mp4"
        runtime.download(EXAMPLE, sample, "Downloading the speech example", task, progress)
        task.run([
            str(runtime.ffmpeg), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
            "-i", "color=s=128x72:r=5", "-i", str(sample), "-shortest",
            "-c:v", "mpeg4", "-c:a", "aac", str(video),
        ], runtime.env)
        record = runtime.transcribe(video, history, task, progress)
        assert record is not None, "Russian speech was not detected"
        transcript_path = history.transcripts / record.transcript_name
        transcript = transcript_path.read_text(encoding="utf-8-sig")
        assert re.search(r"^\[\d+:\d\d:\d\d – \d+:\d\d:\d\d\] .*?[а-яё]", transcript, re.I | re.M)
        spoken_term = re.search(r"[а-яё]{5,}", transcript, re.IGNORECASE)
        assert spoken_term is not None, "Test speech did not contain a term for the glossary check"
        glossary = data_dir / GLOSSARY_FILENAME
        glossary.write_text(json.dumps({
            "version": 1,
            "name": "Проверка словаря",
            "terms": [{"term": "DictatorTestTerm", "variants": [spoken_term[0]]}],
        }), encoding="utf-8")
        # A transcription keeps its initial glossary snapshot until the task ends.
        corrected = runtime.transcribe(video, history, Task(), progress)
        assert corrected is not None
        corrected_text = (history.transcripts / corrected.transcript_name).read_text(encoding="utf-8-sig")
        assert "DictatorTestTerm" in corrected_text, "The bundled worker did not apply the glossary"
        history.delete(corrected.id)
        glossary.unlink()
        # A local recording without an extension must be recognized by its contents.
        unlabelled = data_dir / "Аудиозапись"
        unlabelled.write_bytes(sample.read_bytes())
        imported = runtime.transcribe(unlabelled, history, Task(), progress)
        assert imported is not None, "Audio-only import did not produce a transcript"
        assert (history.transcripts / imported.transcript_name).stat().st_size > 3
        history.delete(imported.id)
        assert unlabelled.exists(), "Removing a transcript must preserve the original audio"
        no_audio = data_dir / "Без звука.mp4"
        task.run([
            str(runtime.ffmpeg), "-hide_banner", "-loglevel", "error", "-i", str(video),
            "-c:v", "copy", "-an", str(no_audio),
        ], runtime.env)
        try:
            runtime.transcribe(no_audio, history, Task(), progress)
        except MediaError as error:
            assert "нет звуковой дорожки" in str(error)
        else:
            raise AssertionError("Video without audio should explain the missing audio stream")
        history.save_note(record.id, "Проверка истории")
        assert any(item.id == record.id and item.note == "Проверка истории" for item in History(data_dir).list())

        query = " ".join(re.findall(r"[а-яё]+", transcript, re.IGNORECASE)[:2]).upper()
        assert record.id in history.search((record,), search_terms(query), Event())
        history.delete(record.id)
        assert not transcript_path.exists() and not history.list()

        if sys.platform in {"win32", "linux", "darwin"}:
            if sys.platform == "darwin":
                devices = runtime.meeting_devices(task)
                assert devices["outputs"] and devices["microphones"]
                print("Core Audio source selection available")
            if sys.platform == "win32":
                devices = runtime.meeting_devices(task)
                print(f"WASAPI devices: {len(devices['microphones'])} microphones, {len(devices['outputs'])} outputs")
            pending = runtime.pending_meeting
            pending.mkdir()
            (pending / "session.json").write_text(json.dumps({
                "id": uuid4().hex, "started_at": datetime.now().astimezone().isoformat(),
            }), encoding="utf-8")
            (pending / "tracks.json").write_text("[48000, 48000]", encoding="utf-8")
            task.run([
                str(runtime.ffmpeg), "-hide_banner", "-loglevel", "error", "-i", str(sample),
                "-ar", "48000", "-ac", "1", "-f", "s16le", str(pending / "0.pcm"),
            ], runtime.env)
            (pending / "1.pcm").write_bytes(bytes(48_000 * 2))
            meeting = runtime.save_pending_meeting(history, task, progress, lambda _: None).record
            audio = history.audio / meeting.audio_name
            transcript = history.transcripts / meeting.transcript_name
            assert audio.is_file() and transcript.is_file() and not runtime.has_pending_meeting()
            assert (flac_duration(audio) or 0) > 1, "Missing meeting duration"
            history.save_note(meeting.id, "Запись встречи")
            assert History(data_dir).list()[0].note == "Запись встречи"
            history.delete(meeting.id)
            assert not audio.exists() and not transcript.exists() and not history.list()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
