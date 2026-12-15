# Ключі для публікації оновлень LocalSearch

Ця папка **не комітиться** в Git.

## `r2_updates.json` (обов’язково для `build_release.py --publish`)

Скопіюйте шаблон і заповніть Access Key з Cloudflare R2 → Manage API Tokens
(Object Read & Write на bucket `localsearch-updates`):

```json
{
  "account_id": "bc820c1a9031881d7514820eb6a925d9",
  "bucket": "localsearch-updates",
  "public_base_url": "https://pub-220a0e66afa04cf2967c9e64be00f07c.r2.dev",
  "access_key_id": "YOUR_ACCESS_KEY_ID",
  "secret_access_key": "YOUR_SECRET_ACCESS_KEY"
}
```

Можна перевикористати token від PDF Portal, якщо scope охоплює кілька bucket, або створити окремий.

Див. також [docs/CLOUDFLARE_R2.md](../docs/CLOUDFLARE_R2.md).
