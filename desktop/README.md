# Dictator

Dictator расшифровывает видео с русской речью на компьютере. FFmpeg извлекает первую звуковую дорожку, Silero выделяет интервалы речи, а GigaAM сохраняет распознанный текст с пунктуацией и таймкодами.

## Запуск

Выберите артефакт из успешной [сборки GitHub Actions](https://github.com/wrkandreev/dictator/actions/workflows/desktop.yml).

| Система | Артефакт | Запуск |
| --- | --- | --- |
| Windows 10 1809 или новее, Windows 11 x64 | `Dictator-Windows-x64` | Распакуйте весь архив, затем запустите `Dictator.exe`. |
| macOS 14 или новее, Apple Silicon | `Dictator-macOS-arm64` | Извлеките `Dictator.app` из ZIP внутри артефакта. Сборка GitHub Actions без нотариального заверения Apple. |
| Linux x64, Ubuntu 22.04 или совместимая система | `Dictator-Linux-x64` | Распакуйте `tar.gz` внутри артефакта, затем запустите `Dictator/Dictator`. |

При первом запуске нужен интернет. Приложение само скачает FFmpeg, среду Python, библиотеки и модели. Затем распознавание работает локально.

На экране **Новая запись** выберите видео или перетащите его в окно. После обработки откроется стенограмма. Экран **История** показывает предыдущие записи и заметки. В карточке можно скопировать весь текст стенограммы, скопировать локальный путь к TXT и сохранить личную заметку. Кнопка **Папка стенограмм** открывает все TXT в файловом менеджере.

В Windows данные находятся в `%LOCALAPPDATA%\Dictator`, в macOS — в `~/Library/Application Support/Dictator`, в Linux — в `~/.local/share/Dictator` или в `$XDG_DATA_HOME/Dictator`. Стенограммы лежат в подпапке `Transcripts`, история и заметки — в `history.sqlite3`.

## Сборка

На целевой платформе запустите из корня репозитория с Python 3.12.

```sh
python desktop/build.py
```

Сборка появится в `desktop/dist`. GitHub Actions запускает каждую сборку на её платформе, проверяет автоматическую подготовку зависимостей и расшифровывает тестовое видео с русской речью.

Приложение загружает зависимости из [релизов uv](https://github.com/astral-sh/uv/releases), [PyPI](https://pypi.org/project/imageio-ffmpeg/), [GigaAM v3 ONNX](https://huggingface.co/istupakov/gigaam-v3-onnx) и [Silero VAD](https://huggingface.co/istupakov/silero-vad-onnx).
