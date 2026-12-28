import ctypes
import hashlib
import json
import os
import platform
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from dictator_desktop.glossary import DEFAULT_IT_GLOSSARY, GLOSSARY_FILENAME, combine_glossaries, read_glossary
from dictator_desktop.history import History, Recording


Progress = Callable[[str, float | None], None]
UV_RELEASE = "https://github.com/astral-sh/uv/releases/download/0.8.22"
UV_ASSETS = {
    ("win32", "x86_64"): (
        "uv-x86_64-pc-windows-msvc.zip",
        "5049375aa2a5162f132b2c1cb992e25d42d47d934cab8c174dbe6f60973dcc12",
    ),
    ("darwin", "arm64"): (
        "uv-aarch64-apple-darwin.tar.gz",
        "3f61099e261e449527141dbf125629fab33ad696468c8c90cebbac40185a306c",
    ),
    ("linux", "x86_64"): (
        "uv-x86_64-unknown-linux-gnu.tar.gz",
        "741ff1f5742c5a4a25d2f829e8395355e43f7a5ae2ebc6368e9ae2df0efb69cf",
    ),
}
PYTHON_VERSION = "3.12"
REQUIREMENTS = (
    "onnx-asr[cpu]==0.13.0",
    "onnxruntime==1.24.3",
    "imageio-ffmpeg==0.8.2",
    "msvc-runtime==14.51.36231; sys_platform == 'win32'",
    "pyaudiowpatch==0.2.12.9; sys_platform == 'win32'",
    "soundcard==0.4.6; sys_platform == 'linux'",
)
GIGAAM_URL = "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/7f6d12bba540bd0b3bb1c198ad18d7e5b0f043c2"
SILERO_URL = "https://huggingface.co/istupakov/silero-vad-onnx/resolve/4eb445749f1adca3812a6a971e870c7d344d733d"
MODEL_FILES = {
    "gigaam": (
        GIGAAM_URL,
        (
            "config.json",
            "v3_e2e_rnnt_encoder.int8.onnx",
            "v3_e2e_rnnt_decoder.int8.onnx",
            "v3_e2e_rnnt_joint.int8.onnx",
            "v3_e2e_rnnt_vocab.txt",
        ),
    ),
    "silero": (SILERO_URL, ("config.json", "silero_vad.onnx")),
}


class Cancelled(Exception):
    pass


class ProcessError(RuntimeError):
    pass


@dataclass(frozen=True)
class MeetingResult:
    record: Recording
    warning: str = ""


class Task:
    def __init__(self):
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.process: subprocess.Popen | None = None

    def check(self) -> None:
        if self.cancelled.is_set():
            raise Cancelled

    def cancel(self) -> None:
        self.cancelled.set()
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass

    def set_paused(self, paused: bool) -> bool:
        with self.lock:
            process = self.process
            if process is None or process.stdin is None or process.poll() is not None:
                return False
            try:
                process.stdin.write("P" if paused else "R")
                process.stdin.flush()
                return True
            except (OSError, ValueError):
                return False

    def run(
        self, args: list[str], env: dict[str, str], on_line: Callable[[str], None] | None = None,
        *, stop: threading.Event | None = None,
    ) -> None:
        with tempfile.TemporaryFile() as errors:
            with self.lock:
                self.check()
                frozen_windows = sys.platform == "win32" and getattr(sys, "frozen", False)
                if frozen_windows:
                    ctypes.windll.kernel32.SetDllDirectoryW(None)
                try:
                    self.process = subprocess.Popen(
                        args,
                        env=env,
                        stdin=subprocess.PIPE if stop is not None else subprocess.DEVNULL,
                        stdout=subprocess.PIPE if on_line else subprocess.DEVNULL,
                        stderr=errors,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                finally:
                    if frozen_windows:
                        ctypes.windll.kernel32.SetDllDirectoryW(sys._MEIPASS)
                process = self.process

            if stop is not None:
                def stop_capture() -> None:
                    stop.wait()
                    process.stdin.close()
                    try:
                        process.wait(timeout=12)
                    except subprocess.TimeoutExpired:
                        process.kill()

                stopper = threading.Thread(target=stop_capture, daemon=True)
                stopper.start()
            try:
                if process.stdout is not None:
                    for line in process.stdout:
                        on_line(line)
                status = process.wait()
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                if process.stdout is not None:
                    process.stdout.close()
                if stop is not None:
                    stop.set()
                    stopper.join()
                with self.lock:
                    self.process = None

            self.check()
            if status:
                errors.seek(max(0, errors.tell() - 6000))
                detail = errors.read().decode("utf-8", errors="replace").strip()
                raise ProcessError(detail or f"{Path(args[0]).name} завершился с кодом {status}.")


class Runtime:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.tools = data_dir / "Runtime"
        self.models = data_dir / "Models"
        self.venv = self.tools / "asr-python"
        self.marker = self.tools / "prepared.json"
        self.setup_error = self.tools / "setup-error.txt"
        self.worker = Path(__file__).with_name("recognizer.py")
        self.capture_worker = Path(__file__).with_name("meeting_capture.py")
        self.glossary_options = (True, True, frozenset())
        self.pending_meeting = data_dir / "PendingMeeting"
        self.python = self.venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        self.ffmpeg: Path | None = None
        self.uv = self.tools / ("uv.exe" if os.name == "nt" else "uv")
        self.env = {
            key: value for key, value in os.environ.items()
            if key not in {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "IMAGEIO_FFMPEG_EXE"}
            and not key.startswith("UV_")
        }
        if sys.platform == "linux" and getattr(sys, "frozen", False):
            original = self.env.pop("LD_LIBRARY_PATH_ORIG", None)
            self.env.pop("LD_LIBRARY_PATH", None)
            if original is not None:
                self.env["LD_LIBRARY_PATH"] = original
        self.env.update({
            "PYTHONUTF8": "1",
            "UV_CACHE_DIR": str(self.tools / "uv-cache"),
            "UV_PYTHON_INSTALL_DIR": str(self.tools / "python"),
        })

    def prepare(self, task: Task, progress: Progress) -> None:
        self.tools.mkdir(parents=True, exist_ok=True)
        self.setup_error.unlink(missing_ok=True)
        manifest = {
            "python": PYTHON_VERSION,
            "packages": list(REQUIREMENTS),
            "models": [GIGAAM_URL, SILERO_URL],
        }
        try:
            current = json.loads(self.marker.read_text(encoding="utf-8"))
            needs_packages = current["manifest"] != manifest or not self.python.is_file()
            ffmpeg = self.venv / current["ffmpeg"]
        except (OSError, ValueError, TypeError, KeyError):
            needs_packages = True
            ffmpeg = None
        model_paths = [self.models / model / name for model, (_, names) in MODEL_FILES.items() for name in names]
        if not needs_packages and ffmpeg is not None and ffmpeg.is_file() and all(path.is_file() for path in model_paths):
            self.ffmpeg = ffmpeg
            return

        if needs_packages or ffmpeg is None or not ffmpeg.is_file():
            self.install_uv(task, progress)
            progress("Подготовка Python", None)
            task.run([
                str(self.uv), "--no-config", "venv", "--allow-existing", "--managed-python",
                "--python", PYTHON_VERSION, str(self.venv),
            ], self.env)
            progress("Установка FFmpeg и библиотек распознавания", None)
            task.run([
                str(self.uv), "--no-config", "pip", "install", "--reinstall-package", "imageio-ffmpeg",
                "--only-binary", ":all:",
                "--python", str(self.python), *REQUIREMENTS,
            ], self.env)

        found = []
        task.run([str(self.python), "-c", "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"],
                 self.env, found.append)
        if len(found) != 1:
            raise RuntimeError("Не удалось найти установленный FFmpeg.")
        ffmpeg = Path(found[0].strip())
        if not ffmpeg.is_relative_to(self.venv) or not ffmpeg.is_file():
            raise RuntimeError("Не удалось подготовить локальный FFmpeg.")

        for model, (base_url, filenames) in MODEL_FILES.items():
            for name in filenames:
                destination = self.models / model / name
                if not destination.is_file():
                    label = "Загрузка модели GigaAM" if model == "gigaam" else "Загрузка Silero VAD"
                    self.download(f"{base_url}/{name}", destination, label, task, progress)

        progress("Проверка моделей", None)
        task.run([str(self.python), str(self.worker), str(self.models)], self.env)
        staged = self.marker.with_suffix(".tmp")
        staged.write_text(json.dumps({"manifest": manifest, "ffmpeg": str(ffmpeg.relative_to(self.venv))}),
                          encoding="utf-8")
        staged.replace(self.marker)
        self.ffmpeg = ffmpeg

    def install_uv(self, task: Task, progress: Progress) -> None:
        if self.uv.is_file():
            return
        machine = platform.machine().lower()
        machine = "x86_64" if machine == "amd64" else machine
        asset = UV_ASSETS.get((sys.platform, machine))
        if not asset:
            raise RuntimeError("Для этой операционной системы или архитектуры нет сборки Dictator.")
        filename, digest = asset
        with tempfile.TemporaryDirectory(dir=self.tools) as directory:
            archive = Path(directory) / filename
            temporary = Path(directory) / self.uv.name
            self.download(f"{UV_RELEASE}/{filename}", archive, "Загрузка среды установки", task, progress, digest)
            with temporary.open("wb") as target:
                if archive.suffix == ".zip":
                    with zipfile.ZipFile(archive) as package:
                        executable, = (name for name in package.namelist() if Path(name).name == self.uv.name)
                        with package.open(executable) as source:
                            shutil.copyfileobj(source, target)
                else:
                    with tarfile.open(archive, "r:gz") as package:
                        executable, = (entry for entry in package if entry.isfile() and Path(entry.name).name == "uv")
                        with package.extractfile(executable) as source:
                            shutil.copyfileobj(source, target)
            if os.name != "nt":
                temporary.chmod(0o755)
            task.check()
            temporary.replace(self.uv)

    @staticmethod
    def download(
        url: str, destination: Path, label: str, task: Task, progress: Progress, digest: str | None = None
    ) -> None:
        task.check()
        destination.parent.mkdir(parents=True, exist_ok=True)
        progress(label, None)
        temporary = destination.with_suffix(destination.suffix + ".part")
        checksum = hashlib.sha256()
        context = ssl.create_default_context()
        if getattr(sys, "frozen", False):
            import certifi

            context.load_verify_locations(cafile=certifi.where())
        try:
            with urllib.request.urlopen(url, timeout=30, context=context) as response, temporary.open("wb") as output:
                size = int(response.headers.get("Content-Length", 0))
                written = 0
                while block := response.read(1024 * 1024):
                    task.check()
                    output.write(block)
                    checksum.update(block)
                    written += len(block)
                    if size:
                        progress(label, written * 100 / size)
            if not written or (size and written != size):
                raise RuntimeError(f"Файл скачан не полностью: {destination.name}")
            if digest is not None and checksum.hexdigest() != digest:
                raise RuntimeError(f"Контрольная сумма файла не совпала: {destination.name}")
            task.check()
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)

    def transcribe(self, source: Path, history: History, task: Task, progress: Progress) -> Recording | None:
        source = source.resolve(strict=True)
        if not source.is_file():
            raise ValueError("Выберите видеофайл.")
        progress("Извлечение аудио из видео", None)
        with self.transcript_draft(source, task, progress) as draft:
            return history.save(source, draft) if draft is not None else None

    def transcribe_meeting(self, record: Recording, history: History, task: Task, progress: Progress) -> MeetingResult:
        progress("Подготовка аудиозаписи", None)
        with self.transcript_draft(history.audio / record.audio_name, task, progress) as draft:
            if draft is not None:
                history.save_transcript(record, draft)
        return MeetingResult(record)

    @contextmanager
    def transcript_draft(self, source: Path, task: Task, progress: Progress) -> Iterator[Path | None]:
        if self.ffmpeg is None:
            raise RuntimeError("Сначала подготовьте приложение.")
        with tempfile.TemporaryDirectory(prefix="audio-", dir=self.tools) as directory:
            audio = Path(directory) / "audio.wav"
            transcript = Path(directory) / "transcript.txt"
            self.normalize_audio(source, audio, task)
            if self.recognize_audio(audio, transcript, task, progress):
                progress("Сохранение стенограммы", None)
                task.check()
                yield transcript
            else:
                yield None

    def normalize_audio(self, source: Path, audio: Path, task: Task) -> None:
        try:
            task.run([
                str(self.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin",
                "-protocol_whitelist", "file", "-i", str(source), "-map", "0:a:0",
                "-vn", "-sn", "-dn", "-af", "aresample=async=1:first_pts=0",
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(audio),
            ], self.env)
        except ProcessError as error:
            if "matches no streams" in str(error):
                raise ValueError("В выбранном файле нет звуковой дорожки.") from error
            raise

    def recognize_audio(self, audio: Path, transcript: Path, task: Task, progress: Progress) -> bool:
        def read_progress(line: str) -> None:
            try:
                value = json.loads(line).get("percent")
            except (ValueError, AttributeError):
                return
            if isinstance(value, (int, float)):
                progress("Распознавание речи", value)

        progress("Распознавание речи", 0)
        default_enabled, custom_enabled, disabled_terms = self.glossary_options
        default = [
            entry for entry in read_glossary(DEFAULT_IT_GLOSSARY) if entry["term"] not in disabled_terms
        ] if default_enabled else []
        custom = read_glossary(self.data_dir / GLOSSARY_FILENAME) if custom_enabled else []
        terms = combine_glossaries(default, custom)
        command = [
            str(self.python), str(self.worker), str(self.models), "--audio", str(audio), "--output", str(transcript),
        ]
        if terms:
            with tempfile.TemporaryDirectory(prefix="glossary-", dir=self.tools) as directory:
                snapshot = Path(directory) / GLOSSARY_FILENAME
                snapshot.write_text(json.dumps({"version": 1, "name": "Dictator", "terms": terms}), encoding="utf-8")
                task.run([*command, "--glossary", str(snapshot)], self.env, read_progress)
        else:
            task.run(command, self.env, read_progress)
        task.check()
        return transcript.stat().st_size != 0

    def meeting_devices(self, task: Task) -> dict:
        lines = []
        task.run([str(self.python), str(self.capture_worker), "devices"], self.env, lines.append)
        if not lines:
            raise RuntimeError("Не удалось получить список звуковых устройств.")
        return json.loads(lines[-1])

    def has_pending_meeting(self) -> bool:
        return (self.pending_meeting / "session.json").is_file() and any(
            (path := self.pending_meeting / f"{index}.pcm").is_file() and path.stat().st_size
            for index in range(2)
        )

    def record_meeting(
        self, microphone: str, speaker: str, history: History, task: Task, stop: threading.Event,
        progress: Progress, capture_event: Callable[[dict], None], audio_saved: Callable[[Recording], None],
    ) -> MeetingResult | None:
        if self.has_pending_meeting():
            raise RuntimeError("Сначала сохраните незавершённую запись.")
        self.pending_meeting.mkdir(exist_ok=True)
        (self.pending_meeting / "session.json").write_text(json.dumps({
            "id": uuid4().hex, "started_at": datetime.now().astimezone().isoformat(),
        }), encoding="utf-8")

        warning = ""
        try:
            task.run([
                str(self.python), str(self.capture_worker), "record", "--",
                str(self.pending_meeting), microphone, speaker,
            ], self.env, lambda line: capture_event(json.loads(line)), stop=stop)
        except ProcessError as error:
            if not self.has_pending_meeting():
                raise
            warning = f"Запись прервалась. Сохранена её доступная часть.\n\n{error}"
        if not self.has_pending_meeting():
            return None
        return self.save_pending_meeting(history, task, progress, audio_saved, warning)

    def save_pending_meeting(
        self, history: History, task: Task, progress: Progress,
        audio_saved: Callable[[Recording], None], warning: str = "",
    ) -> MeetingResult:
        directory = self.pending_meeting
        session = json.loads((directory / "session.json").read_text(encoding="utf-8"))
        rates = json.loads((directory / "tracks.json").read_text(encoding="utf-8"))
        audio = directory / "meeting.flac"
        tracks = [
            (source, rate) for index, rate in enumerate(rates)
            if (source := directory / f"{index}.pcm").is_file() and source.stat().st_size
        ]
        if not tracks:
            raise ValueError("В записи нет аудио.")
        if len(tracks) == 1 and not warning:
            warning = "Сохранён звук только с одного устройства."
        progress("Сохранение аудиозаписи", None)
        command = [str(self.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
        for source, rate in tracks:
            command.extend(["-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", str(source)])
        if len(tracks) == 2:
            command.extend([
                "-filter_complex",
                ("[0:a]aresample=48000[mic];[1:a]aresample=48000[output];"
                 "[mic][output]amix=inputs=2:duration=longest:dropout_transition=0"),
            ])
        task.run([*command, "-ar", "48000", "-ac", "1", "-c:a", "flac", str(audio)], self.env)
        record = history.save_meeting(UUID(session["id"]).hex, datetime.fromisoformat(session["started_at"]), audio)
        audio_saved(record)
        for name in ("0.pcm", "1.pcm", "tracks.json", "session.json", "meeting.flac"):
            (directory / name).unlink(missing_ok=True)
        self.transcribe_meeting(record, history, task, progress)
        return MeetingResult(record, warning)
