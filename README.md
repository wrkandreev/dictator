# Dictator

Десктопное приложение для локальной расшифровки аудио и видео с русской речью. FFmpeg извлекает звук, GigaAM распознаёт речь на CPU, а Dictator сохраняет TXT с пунктуацией и таймкодами.

На Windows и Linux можно записывать встречи с микрофона и выбранных наушников или динамиков. После остановки записи Dictator автоматически создаёт стенограмму. Аудио, текст и личная заметка доступны в истории.

Целевые платформы — Windows x64, macOS на Apple Silicon и Linux x64. Интерфейс и обработка файлов используют общий клиент на Python и Qt.

[Скачать релиз](https://github.com/wrkandreev/dictator/releases/latest) · [Инструкция по запуску и сборке](desktop/README.md)

[Исходники Qt 6.10.2](https://github.com/qt/qt5/tree/v6.10.2) · [Исходники PySide6 6.10.2](https://github.com/pyside/pyside-setup/tree/v6.10.2)
