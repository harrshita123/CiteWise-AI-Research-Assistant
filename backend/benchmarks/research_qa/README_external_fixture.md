# External evidence fixture (no web search)

`external_fixture_2007_exchange.json` holds two real PLOS Medicine (2007) publications from the Goodman and Greenland /
Ioannidis exchange. The `content` fields contain only verbatim excerpts (joined by ellipses) that were reviewed for the
recording demo; nothing is paraphrased. They stand in for search-result snippets; they are not full texts.

Use: `scripts/run_isolated_studio.py ... --external-fixture benchmarks/research_qa/external_fixture_2007_exchange.json`.
The isolated API then replays these records instead of calling the search provider (no network request, no credits).
