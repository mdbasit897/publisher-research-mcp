# Architecture

```
MCP client ── server.py (13 tools, input validation, JSON output)
                 └─ service.py  resolve · merge · access · full-text routing · document store
                      ├─ providers/   one adapter per publisher + shared.py (Crossref, Europe PMC, PMC, Unpaywall, arXiv)
                      ├─ parsing/     JATS · Elsevier XML · PDF  → one Document model
                      ├─ merge.py     deduplication and rank fusion
                      ├─ export.py    BibTeX · RIS · CSL-JSON · JSON
                      └─ http.py      pooling · pacing · retries · circuit breaker · cache · credential scoping
```

## Decisions

- **13 tools instead of the 21 suggested.** Overlapping tools (`search_all_providers` / `search_provider`, `get_abstract` /
  `get_paper_metadata`, the two access checks) are one tool with a parameter. All definitions together cost about 2,600 tokens.
- **Outline first.** `get_full_text` returns section ids and sizes; text is read by section. In the 12-article evaluation an
  outline averaged 783 tokens and the full text 15,570.
- **Structured XML before PDF.** XML keeps sections, tables, equations and references. PDF is the last resort, and results from
  it carry a warning.
- **Access is a finding with evidence**, decided per article and never inferred from the publisher's name.
- **A preprint is not the paper.** Authors often leave preprints outdated after publication, so substituting one needs the caller's
  consent on each request. A stored preprint is not reused for a later request without that consent.
- **Doubtful duplicates stay separate.** Any conflicting identifier blocks a merge; title matches also need a matching first author.
- **Failures are data.** Every provider in a search reports its own error, and an outage is never reported as "not found".
- **Shared pacing.** Rate limits are kept in a small file per provider, so several server processes on one machine respect them together.

## Security

- Each credential is attached only to requests for its own provider's host. Redirects are followed by hand so that headers such
  as `X-ELS-APIKey` are dropped when the host changes.
- Keys are absent from cache keys, stored URLs, `repr` and errors; logs and tool output pass through a redactor.
- PDF links that come from metadata must be HTTPS and resolve to public addresses.
- XML is parsed with `defusedxml`. Article text is described to clients as untrusted data.
- `data/` holds the cache, PDFs and logs. Directories are created with mode 700, the cache and PDFs with mode 600.

## Adding a publisher

1. Subclass `Provider` in `providers/`. Set `name`, `label`, `caps`, `windows`, `accepts`, `doi_prefixes`, `crossref_member`,
   and `auth_hosts` if it needs a key.
2. Implement what the API supports: `search`, `lookup`, `full_text`, `check_access`, `citations`, `pdf`. A publisher without an
   API needs only a subclass of `IndexedPublisher` with its DOI prefix.
3. Add the class to `SEARCHABLE` in `providers/__init__.py`, its name to `ProviderName` in `server.py`, and its key variables to
   `config.py`.
4. Add an offline test with a documented response shape, and a live test.
