# Заметки

Настольное приложение для Windows x64. «Заметки» хранят содержимое заметок в SQLite в зашифрованном виде, работают офлайн и синхронизируют изменения между устройствами в локальной сети. Локальная модель предлагает тематические теги по тексту заметки.

## Возможности

- Создание, редактирование и удаление заметок, поиск по заголовку и тексту, фильтрация по тегам.
- Отдельные профили, пароль хранилища и блокировка редактора.
- Синхронизация по HTTPS, очередь офлайн-правок и сравнение конфликтующих версий.
- Подсказка одного из четырёх тегов с помощью модели на основе TF-IDF и MultinomialNB.

## Запуск

**Готовая сборка.** Распакуйте [архив для Windows x64](CourseNotes-Windows-x64.zip) целиком и запустите `CourseNotes\CourseNotes.exe`. Руководство пользователя находится в файле `START.md` внутри архива.

**Из исходников.** Требуется Python 3.13 x64. Откройте PowerShell в корне репозитория.

```powershell
cd source
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv\Scripts\python.exe -m notes_app
```

## Структура репозитория

| Папка | Содержимое |
|---|---|
| [`notes_app`](source/notes_app/) | Клиент на PySide6, защищённое хранилище, синхронизация и подсказка тегов |
| [`sync_server`](source/sync_server/) | Сервис обмена на FastAPI и его SQLite-база |
| [`ml`](source/ml/) и [`data`](source/data/) | Обучение и оценка модели, синтетический корпус заметок |
| [`tests`](source/tests/) | Автотесты клиента и сервиса |
| [`release`](source/release/) | Сборка и проверка Windows-выпуска |
| [`docs`](source/docs/) | Сценарии, архитектура, схемы баз и результаты испытаний |

## Тестирование и сборка

Команды выполняются из папки `source` после создания виртуального окружения.

Автотесты

```powershell
& .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
& .\.venv\Scripts\python.exe -m pytest -q
```

Сборка Windows x64

```powershell
& .\.venv\Scripts\python.exe -m pip install -r requirements-release.txt
& .\.venv\Scripts\python.exe -m release.build
```

По умолчанию сборка сохраняется в `source/dist/windows-x64`.

## Документация

- [Сценарии использования](source/docs/scenarios.md) и [матрица приёмки](source/docs/traceability.md).
- [Описание архитектуры](source/docs/stages/02-design/README.md) и [результаты испытаний](source/docs/stages/04-tests/README.md).
- [Пояснительная записка PDF](<Пояснительная записка.pdf>) | [DOCX](<Пояснительная записка.docx>).
