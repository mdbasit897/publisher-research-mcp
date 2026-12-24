# Contributing

Bug reports, fixes and new publishers are welcome.

**Reporting a problem.** Include the output of `.venv/bin/publisher-research status --live`, the identifier or query you used, and
what you expected. Never post API keys, your `.env`, or text from subscription articles.

**Setting up**

```bash
uv sync --extra dev
git config core.hooksPath scripts/git-hooks   # blocks commits of keys, PDFs and local data
.venv/bin/python -m pytest -n 4
```

**Changing code**

- Add an offline test. It must not need a key or the network.
- For a provider change, also run its live test and say in the pull request whether it passed.
- Use synthetic samples for subscription publishers. Real articles in tests must have an open licence and be credited in
  `tests/fixtures/README.md`.
- Use official APIs and respect documented rate limits. Changes that get around paywalls, logins or bot protection are not accepted.
- Mark a provider as verified in `docs/PROVIDERS.md` only after real requests have succeeded.

**Adding a publisher.** Follow the steps in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#adding-a-publisher).

Especially useful: tests with a Scopus entitlement, a Springer Nature key or an IEEE key, and on Windows.
