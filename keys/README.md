# Ключі для публікації на Cloudflare R2

У Git потрапляють лише **шаблони** з цієї папки.  
Файл із справжніми секретами — `r2_updates.json` — у `.gitignore` і **не** комітиться.

Звичайним користувачам ці ключі **не потрібні** (оновлення йдуть з GitHub Releases).

## `r2_updates.json` (для `build_release.py --publish-r2`)

1. Скопіюйте [`r2_updates.example.json`](r2_updates.example.json) у `r2_updates.json`
2. У Cloudflare R2 створіть API Token з правом **Object Read & Write** на bucket `localsearch-updates`
3. Впишіть Access Key ID і Secret:

```json
{
  "account_id": "bc820c1a9031881d7514820eb6a925d9",
  "bucket": "localsearch-updates",
  "public_base_url": "https://pub-220a0e66afa04cf2967c9e64be00f07c.r2.dev",
  "access_key_id": "YOUR_ACCESS_KEY_ID",
  "secret_access_key": "YOUR_SECRET_ACCESS_KEY"
}
```

Можна взяти той самий токен, що для PDF Portal (якщо він покриває кілька bucket), або створити окремий.

Покроково: [docs/CLOUDFLARE_R2.md](../docs/CLOUDFLARE_R2.md).
