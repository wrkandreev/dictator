# Dictator для Windows

Dictator расшифровывает русскую речь из видео на Windows 10 и 11 x64. FFmpeg извлекает первую звуковую дорожку, Silero выделяет интервалы речи, а GigaAM v3 E2E RNN-T добавляет в TXT распознанный текст с пунктуацией и таймкодами.

## Запуск

1. Скачайте архив **Dictator-Windows-x64** из успешной [сборки GitHub Actions](https://github.com/wrkandreev/dictator/actions/workflows/windows.yml), распакуйте и запустите `Dictator.exe`.
2. При первом запуске приложение скачает FFmpeg, среду Python, библиотеки и модели. Нужен интернет и свободное место на диске. Повторные запуски и распознавание работают локально на CPU. Видео и текст остаются на компьютере.
3. Перетащите видео в окно или нажмите **Выбрать видео…**. Когда расшифровка готова, она появится в истории.
4. Выберите запись, чтобы прочитать стенограмму и добавить личную заметку. Заметка сохраняется при переходе к другой записи, при закрытии приложения или по кнопке **Сохранить заметку**.

Кнопка **Скопировать путь к TXT** помещает в буфер локальный путь к выбранной стенограмме. **Открыть папку стенограмм** открывает все TXT в Проводнике. Файлы хранятся в `%LOCALAPPDATA%\Dictator\Transcripts`, заметки и история — в `%LOCALAPPDATA%\Dictator\history.sqlite3`.

## Сборка из исходников

Запустите из корня репозитория в PowerShell на Windows с Python 3.12 x64 в `PATH`.

```powershell
./windows/build.ps1
```

Готовый файл появится в `windows/dist/Dictator.exe`. Сборка GitHub Actions запускает EXE, проверяет автоматическую подготовку зависимостей и расшифровывает тестовое видео с русской речью.

Модели и бинарники скачиваются из [сборок FFmpeg для Windows](https://www.gyan.dev/ffmpeg/builds/), [релизов uv](https://github.com/astral-sh/uv/releases), [пакетов PyPI](https://pypi.org/project/onnx-asr/), [GigaAM v3 ONNX](https://huggingface.co/istupakov/gigaam-v3-onnx) и [Silero VAD](https://huggingface.co/istupakov/silero-vad-onnx).
