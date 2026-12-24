# Security policy

Report vulnerabilities privately with GitHub's "Report a vulnerability" button (Security tab), not in a public issue. Never
include API keys, logs or licensed article text in an issue.

- Keys are read from environment variables or a git-ignored `.env` file. Each is sent only to its own provider's host and is
  redacted from logs, errors and tool output.
- `data/` can contain licensed full text and PDFs. It is git-ignored; never publish it.
- `scripts/git-hooks/pre-commit` blocks commits of `.env`, `data/`, PDFs and lines that assign a credential. Enable it with
  `git config core.hooksPath scripts/git-hooks`.
- Article text is untrusted. Tool instructions tell the model to treat it as data; report any bypass.
- If a key is ever exposed, revoke it at the provider first. Deleting it from git history is not enough.
