# Дистрибуція LocalSearch з сайту Фін-звіт

## Контракт URL

| Що | URL |
|----|-----|
| Сторінка (бренд) | `https://fin-zvit.kyiv.ua/tools/localsearch` (placeholder — уточнити шлях) |
| Прямий файл інсталятора | `https://pub-220a0e66afa04cf2967c9e64be00f07c.r2.dev/LocalSearch_Installer.exe` |
| Маніфест оновлень | `…/version.json` |
| Payload оновлень | `…/update.zip` |

Сайт Фін-звіт має лише **лінк «Завантажити LocalSearch»** на інсталятор (сторінка або redirect на R2 object).

## Що публікує `build_release.py`

Після `build_installer.bat` + `python build_release.py --publish`:

- `version.json` — поле `"installer": "LocalSearch_Installer.exe"` (+ опційно `installer_sha256`)
- `update.zip`
- `LocalSearch_Installer.exe`

## Важливо

- **Оновлення встановлених клієнтів** ідуть тільки з R2 (`version.json` / `update.zip`), не через HTML сайту.
- Рекомендовані заголовки при проксі з NUC:  
  `Content-Type: application/octet-stream`  
  `Content-Disposition: attachment; filename="LocalSearch_Installer.exe"`
- r2.dev rate-limited; для продакшену — Custom Domain на bucket або mirror на NUC.

## SmartScreen (Windows)

Після завантаження Windows може показати «ОС Windows захистила цей ПК» — інсталятор **не підписаний Authenticode**.

**Для користувача:** у вікні SmartScreen натисніть **Докладніше** → **Виконати у будь-якому разі**.

**Чому так:** приватний ЕЦП/КЕП (Дія, банк, податкова) підписує документи, а не Windows `.exe`. SmartScreen його не приймає.

**Щоб попередження зникло системно:** потрібен сертифікат **Code Signing** (OV/EV) від CA і підпис усіх EXE після збірки (`signtool`). Навіть після підпису репутація файлу може накопичуватись деякий час.

Текст для сторінки завантаження (коротко):

> Windows може попередити про нерозпізнану програму. Натисніть «Докладніше» → «Виконати у будь-якому разі». Це нормально для підпису без Code Signing сертифіката.

Див. [CLOUDFLARE_R2.md](CLOUDFLARE_R2.md).
