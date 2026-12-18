# Підпис маніфесту оновлень (Ed25519)

Приватний ключ **не** комітиться.

1. Згенерувати пару:

```bat
python -c "from pathlib import Path; from app.update.signature import generate_signing_keypair; print(generate_signing_keypair(Path('keys')))"
```

2. Файли:
   - `keys/update_signing.pem` — приватний (лише на машині релізу)
   - `keys/update_signing.pub.pem` — публічний
   - `app/update/public_key.pem` — копія публічного в клієнті

3. Або передати PEM через змінну середовища `LOCALSEARCH_UPDATE_SIGNING_KEY` під час `build_release.py --publish`.
