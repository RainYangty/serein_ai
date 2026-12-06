# Contributing

Thanks for helping improve Serein AI. By submitting a contribution you agree
that it may be distributed under the project license, AGPL-3.0-or-later.

## Development setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[server,dev]'
cp .env.example .env
```

You do **not** need a real QQ bot or a downloaded model to run tests:

```bash
make test
make lint
```

Tests use mock adapters, mock LLMs and temporary SQLite databases.

## Rules

- Never commit `.env`, real QQ AppID/AppSecret, `data/`, `models/` or logs.
- Keep the default `PURE_CHAT=true` behavior working; new optional features should be configurable.
- Add tests for behavior changes.
- Run `make lint` and `make test` before opening a pull request.
- Keep prompts and user-visible text in Chinese unless the feature is explicitly multilingual.
- Do not add code that makes the bot scrape QQ history through unofficial APIs without documenting the platform risk.

## Pull requests

Describe:

1. what changed;
2. how it was tested;
3. any new config or migration;
4. privacy/security impact.

Small, focused PRs are easier to review.
