# Implementation report (2026-12-24)

## State

The server is complete and runs. Elsevier ScienceDirect, the open providers, alphaXiv and Unpaywall are verified against real
services. **Scopus, Springer Nature and IEEE are not**: the test key has no Scopus entitlement, Springer Nature's services were
down on the test date, and the IEEE key is pending.

## Verified with real requests

The 16 live tests for open sources and the alphaXiv test pass.

- Search through PLOS, Frontiers, MDPI, JMIR, ACM, Europe PMC and Crossref, with year filters.
- Structured full text from Frontiers' own XML, PLOS's own XML and PMC Cloud (MDPI, JMIR, PLOS).
- Resolution by DOI, title, Elsevier PII (through Crossref) and arXiv id; a missing DOI is reported as not found.
- Retraction notice for 10.1016/S0140-6736(97)11096-0.
- Citing works (Europe PMC), references for an ACM paper (Crossref), and a PDF download.
- ScienceDirect search, entitlement checks and institutional full text through an SSH tunnel to the campus network. In nine
  articles from 2020 to 2027 the numbers of sections, tables, figures and references matched the raw XML. In five of them, every body
  word of four or more letters was looked for in the extracted headings, text and tables: apart from image placeholder text, none was missing. Two articles from 1992 were refused as not subscribed.
- alphaXiv title lookup, discovery, report, page Q&A and code links; Unpaywall copies of ACM papers (HAL, arXiv).
- A complete session through an MCP client over stdio.

Extraction from 12 recent open articles (3 each from PLOS, Frontiers, MDPI and JMIR): 12 retrieved, all 38 tables with data, no
leftover markup, mean outline 783 tokens against 15,570 for the full text. These counts were not compared with a hand-checked
reference. Review articles often have no section recognisable as "results"; use section ids or headings for those.

## Verified only offline

72 tests cover paging, retries, quota handling, network failure, the circuit breaker, stale cache, batch isolation,
deduplication, version selection, export, hostile XML, and that each key reaches only its own provider. The Scopus, Springer Nature and IEEE adapters are tested with synthetic responses that follow the documentation. Real responses may differ, for
example in the field names of the Scopus REF view.

## Limitations

- MDPI and JMIR articles that are not in PMC, and most ACM articles, have no full text here.
- HTML is not parsed, because no authorised source used here supplies article HTML. JATS, Elsevier XML and PDF are.
- `journals.plos.org` and PMC sometimes answered slowly; one evaluation run needed three retries.
- Crossref was slow on the test date (up to 22 s per request). After 12 s the server continues with Europe PMC where it can and
  states that retraction notices were not checked. A default search took 6 to 16 s and a batch of 25 papers 18 s.
- Filters that a provider cannot apply are reported in `ignored_filters`, not emulated.

## Outstanding

1. Ask the library whether Scopus API access and complete PDFs can be added to the key.
2. Retest Springer Nature when its gateway recovers from HTTP 502.
3. Activate IEEE when the key is approved.
