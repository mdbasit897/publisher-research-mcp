# Troubleshooting

Start with `.venv/bin/publisher-research status --live`. The log is `data/server.log`; credentials are redacted in it.

| Symptom | Cause and fix |
|---|---|
| `missing_credentials` although you edited `.env` | The file was not saved, a variable name differs from `.env.example`, or the server was not restarted. `status` shows yes/no per variable. |
| Elsevier search works but articles are `restricted` | Your network is not recognised: check VPN split tunnelling, and that you are on the university network. Otherwise the library may not subscribe to that title or year. Test in a browser on the same machine. |
| "this network is not entitled to this resource" | If every article is refused, you are on another network (mobile data, home Wi-Fi): join the university network or VPN, or start your tunnel. If only some are refused, the institution does not subscribe to that title, year or product. |
| "cannot connect through the proxy" | `ELSEVIER_PROXY` is set but the tunnel is not running. Start it; no restart of the server is needed. |
| "supplies only the first page of this PDF" | The institution's agreement allows XML full text through the API but not complete PDFs. `get_full_text` returns the whole article. |
| Elsevier `auth_failed` | The key is wrong or lacks the product. Scopus and ScienceDirect are entitled separately. |
| Scopus returns only first authors and no abstracts | The key has the STANDARD view. Ask the library about Scopus API access. |
| `rate_limited` with "quota exhausted" | Elsevier quotas reset every seven days. |
| Springer Nature `provider_unavailable`, HTTP 502 | Their gateway was down on 2026-12-24. Retry later; other providers keep working. |
| MDPI or JMIR article has no full text | It is not in PubMed Central. The publishers' websites reject automated clients. |
| ACM article has no full text | No open copy is known. Set `CONTACT_EMAIL` so Unpaywall can be asked. |
| `provider … is paused` | Three requests in a row failed; the provider is retried after 60 seconds. |
| PLOS search is slow | PLOS allows 10 requests per minute. |
| Garbled tables or symbols | The text came from a PDF (`format: pdf`). Check values in the PDF itself. |
| An old version of an article is shown | `get_full_text(id, refresh=true)` |

**When the IEEE key arrives:** set `IEEE_API_KEY`, then run `.venv/bin/publisher-research status --live ieee` and
`.venv/bin/python -m pytest -m live -k ieee`. The adapter was written from documentation that is several years old, so check the
first results against the website.
