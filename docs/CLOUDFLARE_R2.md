# Cloudflare R2 для LocalSearch

Акаунт: `bc820c1a9031881d7514820eb6a925d9` (той самий, що PDF Portal).

## Створення bucket

1. Dash → **R2 Object Storage** → **Create bucket**
2. Name: `localsearch-updates`
3. Location: **Eastern Europe (EEUR)**
4. Default storage class: **Standard**

## Public Development URL

1. Bucket → **Settings** → **Public Development URL** → **Enable**
2. Скопіюйте URL (уже увімкнено для `localsearch-updates`):
   `https://pub-220a0e66afa04cf2967c9e64be00f07c.r2.dev`
3. Вставте в `keys/r2_updates.json` як `public_base_url` (у коді вже `DEFAULT_UPDATE_BASE_URL`)

> r2.dev rate-limited; для продакшену пізніше можна додати Custom Domain
> (наприклад `localsearch-updates.fin-zvit.kyiv.ua`). Код читає URL з config — міняти білд не треба.

## API Token (publish)

1. R2 → **Manage R2 API Tokens** → Create
2. Permissions: **Object Read & Write** на bucket `localsearch-updates`
3. Збережіть Access Key ID + Secret Access Key у gitignored файл:

```json
{
  "account_id": "bc820c1a9031881d7514820eb6a925d9",
  "bucket": "localsearch-updates",
  "public_base_url": "https://pub-XXXX.r2.dev",
  "access_key_id": "…",
  "secret_access_key": "…"
}
```

Шлях: `keys/r2_updates.json` (див. `keys/README.md`).

Альтернатива — env: `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_PUBLIC_BASE_URL`,
`R2_BUCKET`, `R2_ACCOUNT_ID`, або `LOCALSEARCH_R2_KEYS` / `LOCALSEARCH_UPDATE_BASE_URL`.

## Об’єкти після `build_release.py`

| Key | Призначення |
|-----|-------------|
| `version.json` | Маніфест (version, checksum, notes, installer) |
| `update.zip` | Payload застосунку (3 exe + `_internal`) |
| `LocalSearch_Installer.exe` | Актуальний інсталятор для сайту Фін-звіт |

S3 API endpoint:

`https://bc820c1a9031881d7514820eb6a925d9.r2.cloudflarestorage.com/localsearch-updates`

## Перевірка

```bat
python -m app.indexer.mft_service --status
curl -A "Mozilla/5.0" https://pub-XXXX.r2.dev/version.json
```

Клієнти качають без ключів; publish лише з машини розробника.
