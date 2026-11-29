# Publication identity holdout — 23 November 2026

Seven public PDFs were fetched as complete documents and passed to the production PDF identity verifier. The seven URLs are test inputs only. Publisher landing-page citation metadata was collected separately from the verification responses. For arXiv this is a separate representation of the same registry, rather than independent confirmation of peer review. The files were held out from matcher tuning during this change. Prior exposure in older manual sessions is unknown.

| Discipline and paper | Identifier used by matcher | Sources and status | Title and author comparison | Assessment |
|---|---|---|---|---|
| CS — Adam | arXiv 1412.6980v9 | arXiv preprint | Title, Kingma and Ba matched | Correct repository identity |
| Mathematics — Ricci flow entropy formula | math/0211159v1 | arXiv preprint, DOI absent in returned record | Title and Perelman matched | Correct repository identity |
| Physics — Observation of gravitational waves | 10.1103/physrevlett.116.061102 | Crossref and PubMed published record | Title matched. Registry lists individual authors while arXiv landing metadata lists collaborations | Same publication. Independent author-list check inconclusive |
| Engineering — Google's Neural Machine Translation System | arXiv 1609.08144v2 | arXiv preprint | Title and authors matched | Correct repository identity |
| Medicine — PRISMA Statement | Figure DOI ending .g001 | Unknown | Crossref excluded the figure. No parent record reached title and author matching | Missed genuine publication |
| Biology — ARRIVE Guidelines | No lookup | Unknown | PDF metadata contained a typesetting identifier. The first text line was a one-word section label above the two-line title | Missed genuine publication |
| Social sciences — Facebook Use Predicts Declines in Subjective Well-Being | 10.1371/journal.pone.0069841 and two child identifiers | Unknown | Correct title and registry authors retrieved. Numeric affiliation markers are attached to author surnames in extracted text, preventing exact surname-token matching | Missed genuine publication |

The three preprints were screened using arXiv title and comment fields. The physics record was checked against Crossref updates and PubMed retraction metadata. No complete retraction clearance was measured for the unmatched papers. These results measure identity matching only. All PDF hashes, ground-truth links, matched authors, timestamps and source notes are in results.json. Reproduce from backend with PYTHONPATH=. .venv/bin/python benchmarks/publication_holdout/check.py. This live runner replaces results.json and external records can change.

## Controls

A separate genuine PLOS publication, DOI 10.1371/journal.pone.0349675, was selected by the PubMed Retracted Publication filter (PMID 42247418). The full PDF stayed unverified. The returned reason was generic, so this does not demonstrate that the UI explained the retraction. See retracted.json.

Five constructed PDFs used live providers and the same PDF verifier. A nonexistent DOI, another publication's DOI, and an office notice all stayed unverified. A PDF with the correct PRISMA DOI only on page two matched Crossref and PubMed. Removing the DOI while retaining title and author produced an abstention. The initial control expected a match. Live inspection found five distinct journal DOIs with that title, so those inputs cannot establish the particular PLOS edition. The original control result is preserved in controls.json.

## Application integration

Two additional uploads of genuine CS and mathematics PDF bytes through FastAPI returned HTTP 201. Both moved from pending to verified preprint, reopened with identical stored results, and returned HTTP 404 to another owner. This run used real disposable MongoDB, Chroma and academic providers with test doubles for authenticated identity, embeddings and Cloudinary. Repeating one live PubMed fetch and one live DataCite fetch made exactly one transport call per provider with MongoDB coordination enabled.

In the signed-in Library, the mathematics paper uploaded, reached ready with 39 pages and 164 chunks, and displayed the verified arXiv result after a browser refresh. Searching PMID:19621072 displayed the PRISMA publication and its separate DOI, PMID and PMCID. The signed-in upload is in the user's Library. A live browser retry during a provider outage was not exercised.

## Scope

This run does not establish general accuracy across disciplines. The three genuine misses remain part of this holdout. Any subsequent changes informed by these failures need a fresh unseen collection. Registry coverage varies, and registration or indexing cannot validate scientific claims.

## Regression and live discovery checks

The final backend suite ran 305 tests with isolated MongoDB integration and outage tests enabled. All passed. The frontend suite passed 20 tests and the TypeScript/Vite production build succeeded. Live checks reached Crossref, OpenAlex, arXiv, PubMed and DataCite. A live topic search for wind turbine aerodynamics returned three Crossref results with no provider errors. PubMed returned three admitted records from each of the two four-candidate author searches for David Moher and Moher D. DataCite title search returned two records, and direct DOI lookup parsed published and preprint resource metadata. Dataset, software, report and non-findable exclusions were verified with controlled provider responses.
