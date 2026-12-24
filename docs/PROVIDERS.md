# Providers

Tested on 2026-12-24. "Live-verified" means that real requests succeeded from this machine, not that mocked tests passed.

## Capability and access matrix

| Provider | Search | Metadata / abstract | Full text | References | Citing works | Status |
|---|---|---|---|---|---|---|
| Elsevier ScienceDirect | Boolean, API v2 | yes | XML if entitled or open; PDF depends on the agreement | from XML | – | **Implemented and live-verified** from an entitled network |
| Elsevier Scopus | Boolean and native syntax | yes, entitlement-dependent | – | REF view | REFEID search | **Not verified**: the test key has no Scopus entitlement (HTTP 403, also from the campus network) |
| Springer Nature | Boolean | yes | JATS, open access only | from JATS | – | **Not yet verified**: keys configured, but Springer Nature's API and websites were down (HTTP 502/503) |
| IEEE Xplore | Boolean | yes | not offered by this API | Crossref | – | **Implemented but awaiting credentials** (application under review) |
| alphaXiv | AI-ranked | abstract preview | AI report and page Q&A for arXiv papers | – | – | **Implemented and live-verified** |
| PLOS (incl. PLOS ONE) | Boolean (Solr) | yes | JATS via PMC or PLOS | from JATS | Europe PMC | **Implemented and live-verified** |
| Frontiers | Europe PMC, then Crossref | yes | JATS from frontiersin.org, then PMC | from JATS | Europe PMC | **Implemented and live-verified** |
| MDPI | Europe PMC, then Crossref | yes | JATS via PMC only | from JATS | Europe PMC | **Partially supported**: no full text unless the article is in PMC or an open copy exists elsewhere |
| JMIR | Europe PMC, then Crossref | yes | JATS via PMC only | from JATS | Europe PMC | **Partially supported**: same limit as MDPI |
| ACM | Crossref | metadata; few abstracts | open copies only | Crossref | – | **Partially supported**: live-verified; open copies were found for 2 of 6 recent papers and need `CONTACT_EMAIL` |
| Europe PMC | Boolean | yes | through PMC | – | yes | **Implemented and live-verified** |
| Crossref | relevance only | yes | – | deposited lists | count only | **Implemented and live-verified** |
| Unpaywall | – | – | open PDFs | – | – | **Implemented and live-verified** (needs a contact e-mail) |

**Blocked by provider limitations:** direct retrieval from `www.mdpi.com` (HTTP 403), `dl.acm.org` (HTTP 403) and `www.jmir.org`
(browser challenge). The server does not try to get around these blocks.
**Unsupported:** Springer Nature subscription full text (needs a separate TDM agreement) and IEEE full text (a separate product).

## Access categories

| Status | Meaning | Evidence used |
|---|---|---|
| `open_access` | Open licence, or an open-access flag for this article | Crossref licence, publisher flag, PMC, Europe PMC |
| `subscribed` | Full text delivered because of the institution's entitlement | an article body was returned and the open-access flag is not set |
| `free_to_read` | Readable without a subscription, no open licence found | PMC manuscripts, arXiv, some Unpaywall copies |
| `restricted` | The record exists but no body was delivered | metadata-only answer, or HTTP 401/403 |

Elsevier answers HTTP 200 with metadata even when the caller has no entitlement; this was observed live. The adapter therefore
reports full text only when the XML contains article text, and never caches a metadata-only answer as full text.

Two more results from an entitled campus network:

- Elsevier's `ENTITLED` view answers `ENTITLED` or `OPEN_ACCESS`, and HTTP 403 for titles or years outside the subscription. `check_access`
  uses it, and falls back to retrieving the article.
- For subscription articles the PDF endpoint answered HTTP 200 with only the first page (header `X-ELS-Status: WARNING`), although
  the complete XML was available. The server rejects such partial PDFs.

## Facts and sources

| Provider | Pacing used | Documented limit | Documentation |
|---|---|---|---|
| ScienceDirect | 1 per 0.6 s | search 2/s and 20,000/week; article 10/s and 50,000/week | dev.elsevier.com/api_key_settings.html |
| Scopus | 4/s | search 9/s and 20,000/week; abstracts 9/s and 10,000/week | same |
| Springer Nature | 1 per 0.7 s | not confirmed (docs site was down) | archived docs of 2026-11-03 and the official Python client 0.0.11 |
| IEEE | 1 per 0.3 s | not stated on the pages read; at most 200 records per request | developer.ieee.org/docs |
| alphaXiv | 1/s | assistant quota for `discover_papers` | alphaxiv.org/docs/mcp |
| PLOS | 1 per 6 s and 300/h | 10/min, 300/h, 7,200/day | api.plos.org/solr/faq |
| Crossref | 1/s, one at a time | public pool: 1 search/s, 5 lookups/s, one request in flight | `x-rate-limit-*` and `x-concurrency-limit` response headers |
| PMC Cloud | 5/s | none found | pmc.ncbi.nlm.nih.gov/tools/pmcaws |

- ScienceDirect Search v2 is a `PUT` with at most 250 characters per field and page sizes of 10, 25, 50 or 100. It has no
  document-type filter, so the server reports that filter as ignored.
- PLOS asks crawlers for a 30-second delay on journals.plos.org, so PMC's copy of the same XML is tried first.
- MDPI also runs OAI-PMH (`oai.mdpi.com`). It offers Dublin Core metadata only, which adds nothing to Crossref, so it is not used.
- Europe PMC's `fullTextXML` endpoint timed out in every attempt on the test date. PMC Cloud is used instead.
- MDPI, JMIR and Frontiers are searched through Europe PMC, which covers only their biomedical articles. If it finds fewer
  matches than requested, a plain keyword search falls back to Crossref, which is complete but has no Boolean logic. The `note`
  in each result says which was used.
- Crossref searches took 8 to 13 seconds on the test date and only one request may run at a time. Batches of four or more DOIs
  are therefore fetched in a single request.
