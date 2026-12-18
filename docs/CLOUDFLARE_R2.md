# Cloudflare R2 для LocalSearch

> **Архів.** З 18.12.2026 встановлення й оновлення йдуть лише через GitHub Releases (`GoodAlex83/LocalSearch`). Цей документ не є інструкцією для нових збірок.

Цей документ для **мейнтейнера**: як викласти оновлення на власний CDN (R2). Звичайним користувачам достатньо **GitHub Releases**.

Акаунт Cloudflare: `bc820c1a9031881d7514820eb6a925d9` (той самий, що для PDF Portal).

## Bucket

1. Dashboard → **R2 Object Storage** → **Create bucket**
2. Назва: `localsearch-updates`
3. Регіон: **Eastern Europe (EEUR)**
4. Клас зберігання: **Standard**

## Публічне посилання (Development URL)

1. Відкрийте bucket → **Settings** → **Public Development URL** → **Enable**
2. Скопіюйте URL (для поточного bucket уже увімкнено):  
   `https://pub-220a0e66afa04cf2967c9e64be00f07c.r2.dev`
3. Вставте його в `keys/r2_updates.json` як `public_base_url`  
   (у коді той самий адрес уже заданий як запасний `DEFAULT_UPDATE_BASE_URL`)

> Посилання `r2.dev` має ліміти. Для постійного використання краще пізніше додати свій домен  
> (наприклад `localsearch-updates.fin-zvit.kyiv.ua`). Програма бере URL з конфігу — перезбирати клієнтів не обов’язково.

## API-токен для публікації

1. R2 → **Manage R2 API Tokens** → Create  
2. Права: **Object Read & Write** на bucket `localsearch-updates`  
3. Збережіть Access Key ID і Secret у файл, який **не** комітиться в Git:

Скопіюйте [`keys/r2_updates.example.json`](../keys/r2_updates.example.json) → `keys/r2_updates.json` і заповніть:

```json
{
  "account_id": "bc820c1a9031881d7514820eb6a925d9",
  "bucket": "localsearch-updates",
  "public_base_url": "https://pub-XXXX.r2.dev",
  "access_key_id": "…",
  "secret_access_key": "…"
}
```

Докладніше: [`keys/README.md`](../keys/README.md).

Або через змінні середовища:  
`R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_PUBLIC_BASE_URL`, `R2_BUCKET`, `R2_ACCOUNT_ID`,  
або шляхи `LOCALSEARCH_R2_KEYS` / `LOCALSEARCH_UPDATE_BASE_URL`.

## Що з’являється в bucket після публікації

| Файл | Навіщо |
|-----|--------|
| `version.json` | Версія, контрольна сума, нотатки, ім’я інсталятора |
| `update.zip` | Пакунок програми (exe + `_internal`) |
| `LocalSearch_Installer.exe` | Інсталятор для сторінки завантаження |

S3 endpoint:

`https://bc820c1a9031881d7514820eb6a925d9.r2.cloudflarestorage.com/localsearch-updates`

## Публікація

Спочатку зберіть реліз локально, потім:

```bat
python build_release.py --no-bump --publish-r2
```

(Основний шлях для всіх — GitHub Release без цього прапора.)

Перевірити маніфест:

```bat
curl -A "Mozilla/5.0" https://pub-XXXX.r2.dev/version.json
```

Клієнти завантажують оновлення **без** ваших ключів. Ключі потрібні лише на машині, з якої ви викладаєте файли.
