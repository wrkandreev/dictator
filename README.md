# Dictator

Десктопное приложение для локальной расшифровки видео с русской речью. FFmpeg извлекает звук, GigaAM распознаёт речь на CPU, а Dictator сохраняет TXT с пунктуацией и таймкодами.

Целевые платформы — Windows x64, macOS на Apple Silicon и Linux x64. Интерфейс и обработка видео используют общий клиент на Python и Qt. GitHub Actions публикует сборки после проверки на соответствующей платформе.

[Инструкция по запуску и сборке](desktop/README.md) · [Скачать сборку](https://github.com/wrkandreev/dictator/actions/workflows/desktop.yml)

[Исходники Qt 6.10.2](https://github.com/qt/qt5/tree/v6.10.2) · [Исходники PySide6 6.10.2](https://github.com/pyside/pyside-setup/tree/v6.10.2)
