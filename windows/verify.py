"""Verify an installed runtime using a short Russian speech example."""

import os
import re
import tempfile
from pathlib import Path

from dictator_windows.history import History
from dictator_windows.runtime import Runtime, Task


EXAMPLE = "https://huggingface.co/csukuangfj/tmp-files/resolve/main/GigaAM/example.wav"


def main() -> None:
    data_dir = Path(os.environ["LOCALAPPDATA"]) / "Dictator"
    runtime = Runtime(data_dir)
    history = History(data_dir)
    task = Task()

    def progress(label: str, amount: float | None) -> None:
        if amount is None:
            print(label, flush=True)

    runtime.prepare(task, progress)
    with tempfile.TemporaryDirectory() as directory:
        sample = Path(directory) / "speech.wav"
        video = Path(directory) / "Проверка с пробелами.mp4"
        runtime.download(EXAMPLE, sample, "Downloading the speech example", task, progress)
        task.run([
            str(runtime.ffmpeg), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
            "-i", "color=s=128x72:r=5", "-i", str(sample), "-shortest",
            "-c:v", "mpeg4", "-c:a", "aac", str(video),
        ], runtime.env)
        record = runtime.transcribe(video, history, task, progress)
        assert record is not None, "Russian speech was not detected"
        transcript = (history.transcripts / record.transcript_name).read_text(encoding="utf-8-sig")
        assert re.search(r"^\[\d+:\d\d:\d\d – \d+:\d\d:\d\d\] .*?[а-яё]", transcript, re.I | re.M)
        history.save_note(record.id, "Проверка истории")
        persisted = History(data_dir).list()
        assert any(item.id == record.id and item.note == "Проверка истории" for item in persisted)


if __name__ == "__main__":
    main()
