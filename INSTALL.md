# Встановлення LocalSearch

Завантажте **один файл** і запустіть його — решта підтягнеться сама.

## 1. Завантажити

| Що | Посилання |
|---|---|
| Інсталятор (GitHub) | [LocalSearch_Installer.exe](https://github.com/GoodAlex83/LocalSearch/releases/latest/download/LocalSearch_Installer.exe) |
| Інсталятор (CDN / R2) | [LocalSearch_Installer.exe](https://pub-220a0e66afa04cf2967c9e64be00f07c.r2.dev/LocalSearch_Installer.exe) |
| Сторінка релізу | [Releases](https://github.com/GoodAlex83/LocalSearch/releases/latest) |
| Сторінка завантаження | [fin-zvit.kyiv.ua/tools/localsearch](https://fin-zvit.kyiv.ua/tools/localsearch) |

## 2. Запустити

1. Відкрийте `LocalSearch_Installer.exe`.
2. У меню оберіть **«Встановити / оновити»**.
3. За потреби змініть папку (за замовчуванням `%LOCALAPPDATA%\LocalSearch`).
4. Залиште увімкненими ярлик і фоновий агент (якщо потрібні).
5. Натисніть **«Встановити»** і дочекайтесь кроків: підготовка → завантаження → розпакування → налаштування → запуск.

Після завершення відкриється вікно пошуку. Агент з’явиться в системному треї.

Далі: додайте папки, увімкніть агент і за бажанням швидкий індекс NTFS — див. розділ **«Активація швидкого пошуку»** у [README.md](README.md).

## 3. Якщо Windows показує SmartScreen

**Докладніше → Виконати у будь-якому разі** — файл не підписаний Code Signing.

## Видалення

Той самий інсталятор → меню **«Видалити програму»**.  
Опційно можна також стерти індекс і налаштування.

## З коду (для розробників)

Див. [README.md](README.md) — `git clone`, `pip install`, `run.bat`.
