# publisher-research-mcp

[![tests](https://github.com/mdbasit897/publisher-research-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/mdbasit897/publisher-research-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)

An [MCP](https://modelcontextprotocol.io) server that lets AI assistants such as Claude and Codex search scientific publishers
and read papers section by section, using **your own** API keys and your institution's subscriptions.

It covers Elsevier ScienceDirect and Scopus, Springer Nature, IEEE Xplore, alphaXiv, PLOS, Frontiers, MDPI, JMIR, ACM and
Europe PMC. The open sources work without any key.

- **One search, many publishers.** Results are deduplicated and ranked together. Each source reports its own errors.
- **Full text with structure.** Sections, tables, equations and references come from publisher XML where it exists, not from PDF.
- **Published version first.** A preprint is never used in place of a published paper unless you allow it, even if you ask by arXiv id.
- **Clear access status.** Each article is marked open, subscribed, free to read or restricted, with the evidence.
- **Small answers.** The assistant gets an outline first, then reads only the sections it needs. In a test on 12 papers an outline
  averaged about 780 tokens and the full text about 15,600.
- **Traceable.** Every document records its source, licence and retrieval time. Retraction notices are shown.

## Contents

[Providers](#providers) · [Quick start](#quick-start) · [API keys](#api-keys) · [University access](#elsevier-through-your-university) ·
[Connect your assistant](#connect-your-assistant) · [Tools](#tools) · [Example](#example) · [Settings](#settings) ·
[Privacy and licensed content](#privacy-and-licensed-content) · [Limitations](#limitations) · [Troubleshooting](#troubleshooting) ·
[Development](#development)

## Providers

Status on 2026-12-24. "Verified" means that real requests succeeded, not only automated tests with sample data.

| Provider | Key | Search | Full text | Status |
|---|---|---|---|---|
| Elsevier ScienceDirect | yes | yes | subscribed and open articles | Verified |
| Elsevier Scopus | yes, with Scopus entitlement | yes | no | **Not verified** |
| Springer Nature | yes | yes | open-access articles | **Not verified** (service was down) |
| IEEE Xplore | yes | yes | no | **Not verified** (key pending) |
| alphaXiv | yes | arXiv papers | AI reports, questions about a paper | Verified |
| PLOS, Frontiers | no | yes | yes | Verified |
| MDPI, JMIR | no | yes | if the article is in PubMed Central | Verified |
| ACM | no | yes | if an open copy exists elsewhere | Verified |
| Europe PMC, Crossref | no | yes | through PubMed Central | Verified |

PubMed Central, Unpaywall and arXiv are used behind the scenes to find open full text. The details, limits and sources are in
[docs/PROVIDERS.md](docs/PROVIDERS.md).

## Quick start

You need Python 3.10 or newer, [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git. Tests run on Linux and
macOS. Windows is untested.

```bash
git clone https://github.com/mdbasit897/publisher-research-mcp.git
cd publisher-research-mcp
uv sync
```

Try it straight away, without any key:

```bash
.venv/bin/publisher-research search "wearable glucose prediction" -p plos -p europepmc -n 3
```

Then [add your keys](#api-keys) and [connect your assistant](#connect-your-assistant).

## API keys

Every key is optional. A provider without a key is skipped, and the rest keep working.

```bash
cp .env.example .env
chmod 600 .env      # only you can read it
```

Open `.env` in an editor and fill in what you have:

| Variable | Where to get it |
|---|---|
| `ELSEVIER_API_KEY` | [dev.elsevier.com](https://dev.elsevier.com). Full text also needs [university access](#elsevier-through-your-university) |
| `ELSEVIER_INST_TOKEN` | Optional. Issued by Elsevier or your library |
| `SPRINGER_META_API_KEY`, `SPRINGER_OPENACCESS_API_KEY` | [dev.springernature.com](https://dev.springernature.com). Two separate keys |
| `IEEE_API_KEY` | [developer.ieee.org](https://developer.ieee.org). Needs approval |
| `ALPHAXIV_API_KEY` | [alphaxiv.org](https://www.alphaxiv.org), under Settings > MCP/API |
| `CONTACT_EMAIL` | Your own address. Turns on Unpaywall, and is sent only to Unpaywall and Crossref |

Check the result. This prints yes or no for each key, never the key itself, and sends a small request to every configured provider:

```bash
.venv/bin/publisher-research status --live
```

## Elsevier through your university

An Elsevier key alone is not enough. Full text is released only when the request comes from a network that Elsevier recognises as a
subscriber. From other networks, even searches were refused in our tests.

- **On campus or on the university VPN:** nothing else to set up.
- **Elsewhere, if you may log in to a computer on campus:** open an SSH tunnel through it. Only Elsevier requests use the tunnel.

  ```bash
  ssh -D 1080 -f -N you@campus-host                        # each time
  echo 'ELSEVIER_PROXY=socks5h://127.0.0.1:1080' >> .env   # once
  ```

- **With an institution token:** set `ELSEVIER_INST_TOKEN`.

To confirm it, run `.venv/bin/publisher-research status --live sciencedirect` and look for `"institutional_full_text": true`.
Follow your institution's rules on remote access and on text mining.

## Connect your assistant

Run these commands from the project folder. Your keys stay in `.env` and do not go into the assistant's configuration.

**Claude Code**

```bash
claude mcp add --scope user publisher-research -- "$PWD/.venv/bin/publisher-research-mcp"
```

**Codex CLI**

```bash
codex mcp add publisher-research -- "$PWD/.venv/bin/publisher-research-mcp"
```

**Claude Desktop, Cursor and other clients with an `mcpServers` setting**

```json
{
  "mcpServers": {
    "publisher-research": {
      "command": "/ABSOLUTE/PATH/TO/publisher-research-mcp/.venv/bin/publisher-research-mcp",
      "args": []
    }
  }
}
```

Restart the assistant afterwards, and again whenever you change `.env`. In Claude Code, `/mcp` shows whether the server is connected.

## Tools

| Tool | What it does |
|---|---|
| `search_papers` | Searches one, several or all providers. Filters: title, author, journal, subject, years, type, open access |
| `get_papers` | Metadata and abstracts for up to 25 papers |
| `check_access` | Says whether you can read each paper, and why |
| `get_full_text` | Fetches a paper and returns its outline |
| `read_sections` | Reads sections by id, heading, or kind, such as `methods`, `results` or `limitations` |
| `find_in_paper` | Finds words or exact phrases in text, tables and captions |
| `get_media` | Tables as Markdown, figure captions, supplementary files |
| `get_references` | Works the paper cites |
| `get_citations` | Works that cite the paper |
| `download_paper` | Saves the PDF, if you are entitled to it or an open copy exists |
| `export_citations` | BibTeX, RIS, CSL-JSON or JSON |
| `alphaxiv_insights` | For arXiv papers: AI-written report, relevant pages for your questions, code links |
| `list_providers` | What is configured and working |

Papers can be given as a DOI, `pmid:…`, PMCID, PII, EID, `scopus_id:…`, arXiv id, `ieee:…`, article URL or title.

## Example

Ask your assistant in plain language:

> Find studies on wearable glucose prediction since 2023, tell me which I can read, and compare the methods and sample sizes of the
> three most relevant.

The assistant searches, checks access, opens outlines, and reads only the methods sections. To check a single number it can do this:

```text
find_in_paper("10.1371/journal.pone.0000308", ["69%"])
```

```json
{"id": "doi:10.1371/journal.pone.0000308", "source": "pmc", "matches": 3, "passages": [
  {"section": "S2", "title": "Results", "text": "… citation rate (69% increase in citation count; 95% confidence interval: 18 to 143%, p = 0.006) …"},
  {"section": "T2", "title": "Table 2", "text": "… | Make data publicly available | 69% (18 to 143%) | 0.006 | …"}]}
```

<sub>Shortened output. Article: Piwowar, Day and Fridsma (2007), CC BY.</sub>

[docs/WORKFLOWS.md](docs/WORKFLOWS.md) has more: evidence tables for systematic reviews, quotation checks, following citations.

### Access status

| Status | Meaning |
|---|---|
| `open_access` | Open licence or open-access flag for this article |
| `subscribed` | Available because of your institution's subscription |
| `free_to_read` | Readable without a subscription, no open licence found |
| `restricted` | The record exists, but you cannot get the full text here |

### Which version you get

For every PDF or full text, `version` says what was delivered:

1. `published`: the publisher's final version. Always tried first, from every available source.
2. `accepted`: the author's peer-reviewed manuscript, used only if the published version cannot be retrieved.
3. `preprint`: used for a published paper only with `allow_preprint=true`. Otherwise the answer explains what failed and links both.

If you give an arXiv id, the server looks for the published paper by DOI and by title and author. Papers from conferences without
DOIs, such as ICLR, are delivered from arXiv and labelled. Matching by title can miss a paper whose title changed on publication.

### Command line

The same installation has a small command for checks and maintenance:

```bash
.venv/bin/publisher-research access 10.1371/journal.pone.0000308
.venv/bin/publisher-research outline 10.1371/journal.pone.0000308
.venv/bin/publisher-research read 10.1371/journal.pone.0000308 methods
.venv/bin/publisher-research purge --expired
```

## Settings

These are optional and go in `.env`.

| Variable | Default | Meaning |
|---|---|---|
| `ELSEVIER_PROXY` | none | SOCKS or HTTP proxy used only for Elsevier |
| `HTTP_TIMEOUT` | 30 | Seconds to wait for a response |
| `PROVIDER_DEADLINE` | 45 | Longest time one provider may take in a request |
| `DOWNLOAD_DEADLINE` | 150 | The same for full text and PDFs. Raise it on slow connections |
| `MAX_CONCURRENCY` | 4 | Parallel requests per provider |
| `CACHE_DAYS` | 14 | How long searches and metadata are kept |
| `FULLTEXT_CACHE_DAYS` | 90 | How long full text is kept |
| `MAX_DOWNLOAD_MB` | 60 | Largest accepted download |
| `LOG_LEVEL` | INFO | Detail in `data/server.log` |

## Privacy and licensed content

- **Keys** are sent only to the provider they belong to, and are removed from logs, errors and results.
- **Your searches** go to the providers you query. The server collects no usage data.
- **Article text goes to your AI assistant.** If the assistant runs in the cloud, so does the text you read with it. Check that your
  institution's licence allows this for subscribed content.
- **Local files** in `data/` can contain licensed articles. The folder is ignored by Git. Do not share or publish it. To delete
  stored Elsevier content, run `.venv/bin/publisher-research purge --provider sciencedirect` and remove files from `data/pdfs/`.
- **Publisher terms apply.** Elsevier, for example, permits text mining for non-commercial research under your institution's
  agreement. This tool does not bypass paywalls, logins or bot protection.

## Limitations

- MDPI, JMIR and ACM block automated access to their websites, so their papers can be read only when a copy exists in PubMed
  Central or an open repository.
- Springer Nature subscription articles and IEEE full text are not available through the APIs used here.
- Elsevier may supply complete XML but only the first page of a PDF. Such PDFs are rejected; `get_full_text` returns the whole article.
- Text taken from PDFs can have broken tables and equations. Results from a PDF say so.
- Boolean search for MDPI, JMIR and Frontiers covers their biomedical articles only.
- AI assistants make mistakes. Check important numbers and quotations against the paper.

## Troubleshooting

| Problem | What to do |
|---|---|
| A key is reported as missing | Save `.env`, compare the variable name with `.env.example`, restart the assistant |
| "this network is not entitled to this resource" | You are off campus or the tunnel is down. If only some articles fail, your library does not subscribe to them |
| "cannot connect through the proxy" | Start the SSH tunnel |
| `published_version_unavailable` | Open the DOI link in your browser, retry later, or allow the preprint |
| `provider_unavailable` | The provider is down or slow. Other providers keep working |
| `rate_limited` | Wait, or use another provider |

More in [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md). When you open an issue, include the output of
`.venv/bin/publisher-research status --live`. It contains no keys.

## Development

```bash
uv sync --extra dev
.venv/bin/python -m pytest -n 4               # offline, a few seconds
.venv/bin/python -m pytest -m live -n 2 -rs   # real APIs, skips providers without keys
```

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains the design and how to add a publisher. Contributions are welcome: see
[CONTRIBUTING.md](CONTRIBUTING.md). Report security problems privately, as described in [SECURITY.md](SECURITY.md).

## Licence and affiliation

The code is released under the [MIT licence](LICENSE). Articles retrieved with it remain under their publishers' terms. This project is
independent and is not affiliated with or endorsed by any publisher or service named here.

It relies on data and services from Crossref, Europe PMC, PubMed Central (NIH/NLM), Unpaywall, PLOS, arXiv and alphaXiv. Thank you to
arXiv for use of its open access interoperability.
