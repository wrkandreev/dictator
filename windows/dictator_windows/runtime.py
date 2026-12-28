import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from dictator_windows.history import History, Recording


Progress = Callable[[str, float | None], None]
UV_URL = "https://github.com/astral-sh/uv/releases/download/0.8.22/uv-x86_64-pc-windows-msvc.zip"
UV_SHA256 = "5049375aa2a5162f132b2c1cb992e25d42d47d934cab8c174dbe6f60973dcc12"
FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.0.2-essentials_build.zip"
FFMPEG_SHA256 = "60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba"
PYTHON_VERSION = "3.12"
REQUIREMENTS = (
    "onnx-asr[cpu]==0.13.0",
    "onnxruntime==1.24.3",
    "msvc-runtime==14.51.36231; sys_platform == 'win32'",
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

    def run(
        self, args: list[str], env: dict[str, str], on_line: Callable[[str], None] | None = None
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
                        stdin=subprocess.DEVNULL,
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
        self.python = self.venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        self.ffmpeg = self.tools / "ffmpeg.exe" if os.name == "nt" else Path(shutil.which("ffmpeg") or "ffmpeg")
        self.uv = self.tools / "uv.exe" if os.name == "nt" else Path(shutil.which("uv") or "uv")
        self.env = {
            key: value for key, value in os.environ.items()
            if key not in {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"} and not key.startswith("UV_")
        }
        self.env.update({
            "PYTHONUTF8": "1",
            "UV_CACHE_DIR": str(self.tools / "uv-cache"),
            "UV_PYTHON_INSTALL_DIR": str(self.tools / "python"),
        })

    def prepare(self, task: Task, progress: Progress) -> None:
        self.tools.mkdir(parents=True, exist_ok=True)
        self.setup_error.unlink(missing_ok=True)
        if os.name == "nt":
            self.install_executable(self.uv, UV_URL, UV_SHA256, "uv", task, progress)
            self.install_executable(self.ffmpeg, FFMPEG_URL, FFMPEG_SHA256, "FFmpeg", task, progress)

        manifest = {
            "python": PYTHON_VERSION,
            "packages": list(REQUIREMENTS),
            "models": [GIGAAM_URL, SILERO_URL],
        }
        if self.marker.is_file():
            try:
                current = json.loads(self.marker.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                current = None
        else:
            current = None
        model_paths = [self.models / model / name for model, (_, names) in MODEL_FILES.items() for name in names]
        if current == manifest and self.python.is_file() and all(path.is_file() for path in model_paths):
            return

        if current != manifest or not self.python.is_file():
            progress("Подготовка Python", None)
            task.run([
                str(self.uv), "--no-config", "venv", "--allow-existing", "--managed-python",
                "--python", PYTHON_VERSION, str(self.venv),
            ], self.env)
            progress("Установка библиотек распознавания", None)
            task.run([
                str(self.uv), "--no-config", "pip", "install", "--only-binary", ":all:",
                "--python", str(self.python), *REQUIREMENTS,
            ], self.env)

        for model, (base_url, filenames) in MODEL_FILES.items():
            for name in filenames:
                destination = self.models / model / name
                if not destination.is_file():
                    label = "Загрузка модели GigaAM" if model == "gigaam" else "Загрузка Silero VAD"
                    self.download(f"{base_url}/{name}", destination, label, task, progress)

        progress("Проверка моделей", None)
        task.run([str(self.python), str(self.worker), str(self.models)], self.env)
        staged = self.marker.with_suffix(".tmp")
        staged.write_text(json.dumps(manifest), encoding="utf-8")
        staged.replace(self.marker)

    def install_executable(
        self, destination: Path, url: str, digest: str, name: str, task: Task, progress: Progress
    ) -> None:
        if destination.is_file():
            return
        with tempfile.TemporaryDirectory(dir=self.tools) as directory:
            archive = Path(directory) / "download.zip"
            self.download(url, archive, f"Загрузка {name}", task, progress, digest)
            with zipfile.ZipFile(archive) as package:
                executable, = (entry for entry in package.namelist() if Path(entry).name == destination.name)
                temporary = Path(directory) / destination.name
                with package.open(executable) as source, temporary.open("wb") as target:
                    shutil.copyfileobj(source, target)
                task.check()
                temporary.replace(destination)

    @staticmethod
    def download(
        url: str, destination: Path, label: str, task: Task, progress: Progress, digest: str | None = None
    ) -> None:
        task.check()
        destination.parent.mkdir(parents=True, exist_ok=True)
        progress(label, None)
        temporary = destination.with_suffix(destination.suffix + ".part")
        checksum = hashlib.sha256()
        try:
            with urllib.request.urlopen(url, timeout=30) as response, temporary.open("wb") as output:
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
        with tempfile.TemporaryDirectory(prefix="audio-", dir=self.tools) as directory:
            audio = Path(directory) / "audio.wav"
            transcript = Path(directory) / "transcript.txt"
            progress("Извлечение аудио из видео", None)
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

            def read_progress(line: str) -> None:
                try:
                    value = json.loads(line).get("percent")
                except (ValueError, AttributeError):
                    return
                if isinstance(value, (int, float)):
                    progress("Распознавание речи", value)

            progress("Распознавание речи", 0)
            task.run([
                str(self.python), str(self.worker), str(self.models), "--audio", str(audio), "--output", str(transcript),
            ], self.env, read_progress)
            task.check()
            if transcript.stat().st_size == 0:
                return None
            progress("Сохранение стенограммы", None)
            return history.save(source, transcript)
