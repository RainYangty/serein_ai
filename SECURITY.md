# Security Policy

## Reporting

Please do not open a public issue for a vulnerability or leaked credential.

Use the repository's private security advisory feature, or contact the maintainer privately. Include:

- affected version/commit;
- reproduction steps;
- impact;
- any suggested fix.

## Credentials

- `.env` is ignored by git and must never be committed.
- QQ `AppSecret`, `API_TOKEN`, OneBot access tokens and database contents are sensitive.
- If a secret is exposed, rotate it immediately in the QQ Open Platform / OneBot configuration.
- If a database or media directory is exposed, remove it from the release artifact and rotate any tokens that appeared in logs.

## Deployment

- Run the bot as a dedicated non-root user.
- Set `API_TOKEN` whenever the API/status server is reachable beyond localhost.
- Restrict `QQ_ALLOWED_GROUP_IDS` in production.
- Keep `data/` and `models/` outside publicly served directories.
