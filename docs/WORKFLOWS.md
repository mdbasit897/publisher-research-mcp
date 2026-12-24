# Example workflows

Each example is a request to the assistant, followed by the tool calls it should lead to.

**Scoping a topic.** "Find recent work on wearable glucose prediction and tell me which papers I can read in full."
1. `search_papers(query="(wearable OR \"smart watch\") AND glucose AND prediction", year_from=2022)`
2. `get_papers([...])` for the abstracts of the promising ones
3. `check_access([...])`

**Extracting evidence for a systematic review.** "Compare sample size, validation and AUC across these eight papers."
1. `get_full_text(id)` for each paper
2. `read_sections(id, ["methods"])`
3. `find_in_paper(id, ["AUC", "area under"])`, then `get_media(id, ids=["T2"])` for the table that holds the value
4. `read_sections(id, ["limitations"])`

Record the section or table id with every extracted value, for example `10.3390/s26237513, T2`.

**Checking a quotation.** `find_in_paper(id, ["exact phrase from the draft"])`. Zero matches means the wording is not in the text.

**Following citations.** `get_references(id)` goes backward and `get_citations(id)` forward. Pass the DOIs you find to `get_papers`.

**Finishing a bibliography.** `export_citations([...], format="bibtex", save_to_file=true)`. Retraction notices appear in `note`.
