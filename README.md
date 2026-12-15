# LocalSearch

Локальний швидкий пошук файлів і документів для Windows (аналог Spotlight). Повністю offline: індекс і пошук на вашому ПК.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

## Архітектура

```
Hotkey / Трей  →  Agent  →  Indexer  →  SQLite
                     ↓
              GUI (--show)
```

| Компонент | Роль |
|---|---|
| **GUI** (`LocalSearch`) | Пошук по SQLite, без скану диска під час запиту |
| **Indexer** | Інкрементальна індексація (окремий процес) |
| **Agent** | Трей, global hotkey, періодичний/watcher scan |

Дані користувача: `%LOCALAPPDATA%\LocalSearch\`

## Встановлення (з вихідного коду)

```bat
git clone https://github.com/GoodAlex83/LocalSearch.git
cd LocalSearch
python -m pip install -r requirements.txt
```

## Запуск (без вікна консолі)

```bat
run.bat              REM GUI через pythonw
run_agent.bat        REM фоновий агент у треї
run_indexer.bat      REM разовий scan
```

Або:

```bat
pythonw -m app.main
pythonw -m app.agent
python -m app.indexer.indexer --scan
```

Гаряча клавіша за замовчуванням: **Ctrl+Shift+Space** (Налаштування → Фоновий агент; якщо зайнята — агент підбирає fallback).

## Оновлення програми

За замовчуванням додаток перевіряє **GitHub Releases** (файли `version.json` + `update.zip` у latest release).

У **Налаштування → Загальні** можна обрати канал:

- **GitHub Releases** (рекомендовано для публічних збірок)
- **Cloudflare R2** (опційний CDN мейнтейнера)

Перевірка: при старті GUI, періодично, або кнопка «Перевірити оновлення».

## Збірка та реліз

```bat
build.bat                      REM 3 exe + update.zip + version.json
build_installer.bat            REM тонкий LocalSearch_Installer.exe (опційно)
python build_release.py --notes "…"
```

`build_release.py` за замовчуванням створює **GitHub Release** (`gh release create`) з `update.zip` і `version.json`.

Опційна публікація на Cloudflare R2 (лише для мейнтейнера з локальними ключами):

```bat
python build_release.py --no-bump --publish-r2
```

Шаблон ключів: [`keys/r2_updates.example.json`](keys/r2_updates.example.json) → скопіювати в `keys/r2_updates.json` (файл у `.gitignore`, **не комітити**). Деталі: [docs/CLOUDFLARE_R2.md](docs/CLOUDFLARE_R2.md).

Бінарники в `dist\LocalSearch\`:

- `LocalSearch.exe` — GUI
- `LocalSearchIndexer.exe` — індексатор
- `LocalSearchAgent.exe` — трей-агент

SmartScreen («нерозпізнана програма») очікуваний без Authenticode — див. [docs/FINZVIT_DOWNLOAD.md](docs/FINZVIT_DOWNLOAD.md).

## Фоновий агент

- Іконка в системному треї (меню: показати пошук, оновити індекс, перезапуск, вихід)
- Global hotkey → показати пошук (single-instance)
- Інкрементальний scan за таймером / watchdog / USN (opt-in)
- Автозапуск: Налаштування → «Запускати агент разом із Windows»

Закриття вікна GUI за замовчуванням **ховає** його; повний вихід — з меню трею агента.

## Windows Search / NTFS

Opt-in у налаштуваннях: виключення з індексу Windows Search, швидкий NTFS metadata helper (UAC). Деталі в UI і нижче в історії змін документації.

## Тести

```bat
python -m pytest tests -q
```

## Безпека

- Локально, без telemetry / cloud API для пошуку документів
- Indexer лише читає файли; запис у SQLite / config / logs
- Секрети publish (R2, токени) лише локально, не в репозиторії

## Ліцензія

[MIT](LICENSE)

## Відомі обмеження

- Скановані PDF без OCR
- Старі `.doc/.xls/.ppt` — лише назва
- Junctions за замовчуванням не обходяться
- Google Drive — лише Mirror Files як локальна папка
