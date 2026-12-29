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
import time
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from dictator_desktop import mac_capture
from dictator_desktop.glossary import (
    DEFAULT_IT_GLOSSARY, GLOSSARY_FILENAME, PERSONAL_GLOSSARY_FILENAME, GlossaryMatcher, combine_glossaries, read_glossary,
)
from dictator_desktop.history import History, Recording
from dictator_desktop.speakers import (
    DIARIZATION_VERSION, MIN_SAMPLE_MS, UNKNOWN, clean_intervals, digest, echo_candidates, export, make_document,
    sample_duration, suggest,
)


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


DIARIZATION_MODEL = (
    "https://huggingface.co/handy-computer/Nemotron-3-Diarization-gguf/resolve/"
    "dfb4385f5adcd8a108821404b787dbf3835b4590/Nemotron-3-Diarization-Q8_0.gguf",
    "8bb6dbb3de10c94f2b413e83e0219f6a7c4a86e3a9be3074e2b46e17b9770028",
)
EMBEDDING_MODEL = (
    "https://huggingface.co/Pawls2theWall/equivl-ecapa-voxceleb-onnx/resolve/"
    "4393ad2afd9af3621bcf602ac49e380c9de8306b/model_fp16.onnx",
    "c59760b0a30dd905e3757cbb9ddf5dde22f9a099dc3e74de77c263cbb202e67c",
)
VOICE_LIBRARY = ("transcribe-cpp==0.6.0", "transcribe-cpp-native==0.6.0")


class Cancelled(Exception):
    pass


class ProcessError(RuntimeError):
    pass


class MediaError(ValueError):
    """A media error that can be shown directly in the import view."""


@dataclass(frozen=True)
class MeetingResult:
    record: Recording
    warning: str = ""


@dataclass(frozen=True)
class SpeakerPreview:
    record: Recording
    document: dict
    revision: str | None
    checksum: str | None


class Task:
    def __init__(self):
        self.cancelled = threading.Event()
        self.capture_pause = threading.Event()
        self.glossary_snapshot = None
        self.team_glossary_revision = None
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
            if sys.platform == "darwin" and self.process is None:
                if paused:
                    self.capture_pause.set()
                else:
                    self.capture_pause.clear()
                return True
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
        *, stop: threading.Event | None = None, idle_timeout: float | None = None,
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
            heartbeat = threading.Condition()
            deadline = time.monotonic() + (idle_timeout or 0)
            timed_out = False
            finished = False
            watch = None
            if idle_timeout is not None:
                def monitor() -> None:
                    nonlocal timed_out
                    with heartbeat:
                        while not finished:
                            remaining = deadline - time.monotonic()
                            if remaining > 0:
                                heartbeat.wait(remaining)
                            else:
                                if process.poll() is None:
                                    timed_out = True
                                    process.kill()
                                return

                watch = threading.Thread(target=monitor, daemon=True)
                watch.start()
            try:
                if process.stdout is not None:
                    for line in process.stdout:
                        if idle_timeout is not None:
                            with heartbeat:
                                deadline = time.monotonic() + idle_timeout
                                heartbeat.notify()
                        on_line(line)
                status = process.wait()
            finally:
                if watch is not None:
                    with heartbeat:
                        finished = True
                        heartbeat.notify()
                    watch.join()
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
            if timed_out:
                raise ProcessError("Модель голосов не сообщает о ходе обработки.")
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
        self.voice_worker = Path(__file__).with_name("speaker_worker.py")
        self.voice_library = self.tools / "voice-library-0.6.0"
        self.voice_options = (False, "mic", False)
        self.glossary_options = (True, True, frozenset())
        self.personal_glossary_enabled = True
        self.team_glossary = (0, [])
        self.server_it_terms = None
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

    def prepare_voice_model(self, task: Task, progress: Progress, *, profiles=False) -> Path:
        if not profiles and not (self.voice_library / "ready").is_file():
            progress("Установка библиотеки разделения голосов", None)
            self.install_uv(task, progress)
            with tempfile.TemporaryDirectory(dir=self.tools) as directory:
                library = Path(directory) / "library"
                task.run([str(self.uv), "--no-config", "pip", "install", "--only-binary", ":all:",
                          "--python", str(self.python), "--target", str(library), *VOICE_LIBRARY], self.env)
                task.run([str(self.python), "-c",
                          "import sys; sys.path.insert(0, sys.argv[1]); import transcribe_cpp", str(library)], self.env)
                (library / "ready").touch()
                if self.voice_library.exists():
                    shutil.rmtree(self.voice_library)
                library.replace(self.voice_library)
        url, checksum = EMBEDDING_MODEL if profiles else DIARIZATION_MODEL
        model = self.models / "voices" / url.rsplit("/", 1)[-1]
        if not model.is_file() or digest(model, task.check) != checksum:
            label = "Загрузка модели голосовых профилей" if profiles else "Загрузка модели разделения голосов"
            self.download(url, model, label, task, progress, checksum)
        return model

    def worker_progress(self, progress: Progress, label: str):
        def read(line: str):
            try:
                percent = json.loads(line).get("percent")
            except (ValueError, AttributeError):
                return
            if isinstance(percent, (int, float)):
                progress(label, percent)

        progress(label, 0)
        return read

    def voice_sources(self, record, history, document, task, relocated=None):
        if record.audio_name:
            return history.meeting_sources(record), {}
        if relocated is None and (not document or not document.get("video")):
            raise ValueError("Укажите исходный аудио- или видеофайл.")
        video = (relocated or Path(document["video"])).resolve()
        if not video.is_file():
            raise ValueError("Исходный файл не найден. Укажите его расположение.")
        checksum = digest(video, task.check)
        if document and checksum != document.get("video_checksum"):
            raise ValueError("Выбран другой файл. Его можно открыть как новую запись.")
        return {"mixed": video}, {"video": str(video), "video_checksum": checksum}

    def relink_video(self, record, history, document, relocated, task, progress):
        progress("Проверка исходного файла", None)
        sources, _ = self.voice_sources(record, history, document, task, relocated)
        task.check()
        history.relink_video(record, document["revision"], sources["mixed"])
        return record

    def speaker_draft(self, sources, task, progress, mode, old=None, **metadata):
        terms = self.capture_glossary(task)
        matcher = GlossaryMatcher(terms) if terms else None
        terms_hash = hashlib.sha256(json.dumps(terms, ensure_ascii=False).encode()).hexdigest()
        speech = {} if old is None else old["speech"]
        turns = {}
        warning = ""
        with tempfile.TemporaryDirectory(prefix="voices-", dir=self.tools) as directory:
            directory = Path(directory)
            wavs = {}
            for role, source in sources.items():
                wav = wavs[role] = directory / f"{role}.wav"
                self.normalize_audio(source, wav, task)
                if old is None:
                    output = directory / f"{role}.json"
                    label = {"mic": "Микрофон", "output": "Звук компьютера", "mixed": "Аудио"}[role]
                    task.run([str(self.python), str(self.worker), str(self.models), "--audio", str(wav),
                              "--output", str(output), "--timed"], self.env,
                             self.worker_progress(progress, f"Распознавание речи · {label}"))
                    speech[role] = json.loads(output.read_text(encoding="utf-8"))
            if not any(speech.values()):
                return None
            roles = [role for role in wavs if (role != "mic" or mode == "room") and speech[role]]
            if roles:
                try:
                    model = self.prepare_voice_model(task, progress)
                    for role in roles:
                        output = directory / f"{role}-turns.json"
                        task.run([str(self.python), str(self.voice_worker), "diarize", str(model), str(wavs[role]),
                                  str(self.voice_library), str(output)], self.env,
                                 self.worker_progress(progress, "Разделение голосов"), idle_timeout=120)
                        turns[role] = json.loads(output.read_text(encoding="utf-8"))
                    if any(not turns[role] for role in roles):
                        warning = "Модель не смогла уверенно разделить некоторые голоса."
                except (OSError, ValueError, RuntimeError) as error:
                    turns = {}
                    warning = "Не удалось разделить голоса. Текст сохранён."
                    if old is not None:
                        raise ValueError("Не удалось повторить разделение голосов. Предыдущий текст сохранён.") from error
            document = make_document(
                {role: True for role in sources}, speech, turns, mode, matcher, warning,
                glossary_checksum=terms_hash, team_glossary_revision=task.team_glossary_revision, diarization_model=DIARIZATION_VERSION if turns else "",
                asr_model=GIGAAM_URL.rsplit("/", 1)[-1], **metadata,
            )
            if {"mic", "output"} <= wavs.keys():
                candidates = echo_candidates(document["rows"])
                if candidates:
                    request, output = directory / "echo.json", directory / "echo-result.json"
                    request.write_text(json.dumps(candidates), encoding="utf-8")
                    try:
                        task.run([str(self.python), str(self.voice_worker), "echo", str(wavs["mic"]),
                                  str(wavs["output"]), str(request), str(output)], self.env,
                                 self.worker_progress(progress, "Проверка эха"), idle_timeout=120)
                        for index in json.loads(output.read_text(encoding="utf-8")):
                            document["rows"][index]["echo"] = True
                    except (OSError, ValueError, ProcessError):
                        pass
        return document

    def preview_speakers(self, record, history, task, progress, repeat_only=False, relocated=None):
        old = history.speaker_document(record.id)
        path = history.transcripts / record.transcript_name
        checksum = digest(path, task.check) if path.is_file() else None
        sources, metadata = self.voice_sources(record, history, old, task, relocated)
        if repeat_only and (not old or set(old["speech"]) != set(sources)):
            raise ValueError("Для этой записи нужна полная расшифровка.")
        mode = self.voice_options[1]
        document = self.speaker_draft(sources, task, progress, mode, old if repeat_only else None, **metadata)
        if not document:
            raise ValueError("Речь не обнаружена.")
        return SpeakerPreview(record, document, old["revision"] if old else None, checksum)

    def speaker_vectors(self, record, history, document, speakers, task, progress, selected_intervals=None):
        excerpts = {}
        for speaker in speakers:
            if speaker == UNKNOWN:
                continue
            intervals = (selected_intervals or {}).get(speaker)
            if intervals is None:
                intervals = clean_intervals(document, speaker)
            if sample_duration(intervals) >= MIN_SAMPLE_MS:
                excerpts[speaker] = intervals
        if not excerpts:
            return {}, {}
        sources, _ = self.voice_sources(record, history, document, task)
        needed = {role for intervals in excerpts.values() for role, _, _ in intervals}
        if not needed.issubset(sources):
            raise ValueError("Исходная аудиодорожка недоступна. Проверьте запись или выберите другие фрагменты.")
        model = self.prepare_voice_model(task, progress, profiles=True)
        with tempfile.TemporaryDirectory(prefix="voice-samples-", dir=self.tools) as directory:
            directory = Path(directory)
            for role in sorted(needed):
                self.normalize_audio(sources[role], directory / f"{role}.wav", task)
            spec, result = directory / "samples.json", directory / "vectors.json"
            spec.write_text(json.dumps(excerpts), encoding="utf-8")
            task.run([str(self.python), str(self.voice_worker), "embed", str(model), str(directory),
                      str(spec), str(result)], self.env,
                     self.worker_progress(progress, "Сравнение голосов"), idle_timeout=120)
            vectors = json.loads(result.read_text(encoding="utf-8"))
        return vectors, excerpts

    def voice_suggestions(self, record, history, document, task, progress, profiles=None):
        if profiles is None:
            profiles = history.profiles()
        if not profiles:
            return {}
        speakers = set(document["labels"]) - set(document["names"]) - {UNKNOWN}
        vectors, _ = self.speaker_vectors(record, history, document, speakers, task, progress)
        return {key: match for key, vector in vectors.items()
                if (match := suggest(vector, profiles, document.get("refused", {}).get(key, []))) is not None}

    def transcribe(self, source: Path, history: History, task: Task, progress: Progress) -> Recording | None:
        source = source.resolve(strict=True)
        if not source.is_file():
            raise ValueError("Выберите аудио или видео.")
        progress("Подготовка звуковой дорожки", None)
        self.capture_glossary(task)
        enabled, mode, _ = self.voice_options
        if enabled:
            document = self.speaker_draft(
                {"mixed": source}, task, progress, mode, video=str(source), video_checksum=digest(source, task.check),
            )
            if document is None:
                return None
            with tempfile.TemporaryDirectory(prefix="voice-export-", dir=self.tools) as directory:
                draft = Path(directory) / "transcript.txt"
                draft.write_bytes(export(document))
                task.check()
                return history.save(source, draft, document)
        with self.transcript_draft(source, task, progress) as draft:
            return history.save(source, draft) if draft is not None else None

    def transcribe_meeting(self, record: Recording, history: History, task: Task, progress: Progress,
                           voice_options=None) -> MeetingResult:
        self.capture_glossary(task)
        progress("Подготовка аудиозаписи", None)
        enabled, mode, _ = self.voice_options if voice_options is None else voice_options
        old = history.speaker_document(record.id)
        if enabled and old is None:
            try:
                document = self.speaker_draft(history.meeting_sources(record), task, progress, mode)
            except (ProcessError, OSError):
                fallback = "Не удалось обработать отдельные источники. Использован общий звук."
            else:
                if document:
                    task.check()
                    history.publish_speakers(record, document, None)
                    return MeetingResult(record, document["warning"])
                return MeetingResult(record)
        else:
            fallback = ""
        with self.transcript_draft(history.audio / record.audio_name, task, progress) as draft:
            if draft is not None:
                history.save_transcript(record, draft)
        return MeetingResult(record, fallback)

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
            message = str(error).lower()
            if "matches no streams" in message or "does not contain any stream" in message:
                raise MediaError("В выбранном файле нет звуковой дорожки.") from error
            if "invalid data found" in message or "decoder not found" in message:
                raise MediaError("Не удалось прочитать аудио. Проверьте формат и целостность файла.") from error
            raise

    def capture_glossary(self, task: Task) -> list:
        if task.glossary_snapshot is None:
            team = self.team_glossary
            task.team_glossary_revision = team[0]
            task.glossary_snapshot = self.glossary_terms(team[1])
        return task.glossary_snapshot

    def glossary_terms(self, team: list | None = None) -> list:
        default_enabled, custom_enabled, disabled_terms = self.glossary_options
        default = [
            entry for entry in self.it_glossary_terms() if entry["term"] not in disabled_terms
        ] if default_enabled else []
        custom = read_glossary(self.data_dir / GLOSSARY_FILENAME) if custom_enabled else []
        personal = read_glossary(self.data_dir / PERSONAL_GLOSSARY_FILENAME) if self.personal_glossary_enabled else []
        return combine_glossaries(default, custom, self.team_glossary[1] if team is None else team, personal=personal)

    def it_glossary_terms(self) -> list:
        return read_glossary(DEFAULT_IT_GLOSSARY) if self.server_it_terms is None else self.server_it_terms

    def recognize_audio(self, audio: Path, transcript: Path, task: Task, progress: Progress) -> bool:
        read_progress = self.worker_progress(progress, "Распознавание речи")
        terms = task.glossary_snapshot if task.glossary_snapshot is not None else self.glossary_terms()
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
        if sys.platform == "darwin":
            task.check()
            return mac_capture.devices()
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
        self.capture_glossary(task)
        if self.has_pending_meeting():
            raise RuntimeError("Сначала сохраните незавершённую запись.")
        self.pending_meeting.mkdir(exist_ok=True)
        (self.pending_meeting / "session.json").write_text(json.dumps({
            "id": uuid4().hex, "started_at": datetime.now().astimezone().isoformat(),
            "voices": list(self.voice_options), "single_source": sys.platform == "darwin" and "off" in (microphone, speaker),
        }), encoding="utf-8")

        warning = ""
        try:
            if sys.platform == "darwin":
                warning = mac_capture.capture(self.pending_meeting, microphone, speaker, stop, task.capture_pause,
                                              task, capture_event)
            else:
                task.run([
                    str(self.python), str(self.capture_worker), "record", "--",
                    str(self.pending_meeting), microphone, speaker,
                ], self.env, lambda line: capture_event(json.loads(line)), stop=stop)
        except (ProcessError, mac_capture.CaptureError) as error:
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
        voice_options = tuple(session.get("voices", (False, "mic", False)))
        tracks = [
            (role, source, rate) for index, (role, rate) in enumerate(zip(("mic", "output"), rates))
            if (source := directory / f"{index}.pcm").is_file() and source.stat().st_size
        ]
        if not tracks:
            raise ValueError("В записи нет аудио.")
        if len(tracks) == 1 and not warning and not session.get("single_source"):
            warning = "Сохранён звук только с одного устройства."
        progress("Сохранение аудиозаписи", None)
        command = [str(self.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
        for _, source, rate in tracks:
            command.extend(["-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", str(source)])
        if len(tracks) == 2:
            command.extend([
                "-filter_complex",
                ("[0:a]aresample=48000[mic];[1:a]aresample=48000[output];"
                 "[mic][output]amix=inputs=2:duration=longest:dropout_transition=0"),
            ])
        task.run([*command, "-ar", "48000", "-ac", "1", "-c:a", "flac", str(audio)], self.env)
        retained = {}
        if voice_options[0]:
            try:
                for role, source, rate in tracks:
                    destination = directory / f"{role}.flac"
                    task.run([str(self.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                              "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", str(source),
                              "-ar", "16000", "-ac", "1", "-c:a", "flac", str(destination)], self.env)
                    retained[role] = destination
            except ProcessError:
                retained.clear()
                warning = "Не удалось сохранить отдельные дорожки. Общая аудиозапись сохранена."
                for role in ("mic", "output"):
                    (directory / f"{role}.flac").unlink(missing_ok=True)
        record = history.save_meeting(UUID(session["id"]).hex, datetime.fromisoformat(session["started_at"]),
                                      audio, retained)
        audio_saved(record)
        for name in ("0.pcm", "1.pcm", "tracks.json", "session.json", "meeting.flac", "mic.flac", "output.flac"):
            (directory / name).unlink(missing_ok=True)
        result = self.transcribe_meeting(record, history, task, progress, voice_options)
        return MeetingResult(record, "\n".join(filter(None, (warning, result.warning))))
