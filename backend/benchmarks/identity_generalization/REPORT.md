# Discovery and PDF identity checks

The comparison targets the exact edition selected from its official publisher or repository. Another edition at rank one is a top-1 miss. A verified result must match the intended identifier. A registry hit alone earns no PDF verification credit.

## Original holdout

| Discipline | Official record / edition | Search rank out of five | PDF result |
|---|---|---:|---|
| Computer science | BERT, ACL conference publication | 1 | Ambiguous |
| Mathematics | Ricci flow with surgery, arXiv | 1 | Correct preprint |
| Physics | On the Origin of Gravity, arXiv | 2 | Correct preprint |
| Engineering | Faster R-CNN, arXiv | 2 | Correct preprint |
| Medicine | Why Most Published Research Findings Are False, PLOS Medicine | 1 | Identity not established |
| Biology | Big Data: Astronomical or Genomical?, PLOS Biology | 1 | Correct publication |
| Social sciences | Aid, Policies, and Growth, American Economic Review | 1 | Download unconfirmed; excluded from PDF scores |
| Interdisciplinary | Ten Simple Rules for Reproducible Computational Research, PLOS | 1 | Correct publication |

Top-1 retrieval was 6/8, Recall@5 was 8/8 and the retrieved target's published/preprint label matched the edition in 8/8. The confirmed PDF results gave 5/7 coverage, 5/5 correct edition classifications among approvals, and 2/7 false negatives. The economics publisher returned HTML on recheck; an earlier parser page count was insufficient evidence of a PDF. The original ledger is preserved. The runner now checks the file signature. The first interdisciplinary landing page returned 404 before search and was replaced. Discovery reported provider errors on 0/8 executed queries. Requests inside PDF verification do not expose a per-provider error ledger.

## Final grouping and ranking changes

Two DataCite records with explicit arXiv landing links had remained ungrouped. After adding URL, edition, title and author checks, both known positive pairs grouped (0/2 before, 2/2 after). They remain distinct records with provenance. Unit tests reject links with an incorrect author or version. This paired regression does not estimate general grouping accuracy.

For Attention Is All You Need, the Vaswani arXiv record moved from position two to position one. A different book chapter with the same title remains separately identified. The search did not establish the original conference edition in the top five.

Three additional previously unused arXiv papers exercised the final implementation. The targets were Neural Machine Translation by Jointly Learning to Align and Translate (rank 1), The Mathematical Universe (rank 2), and Partisan Asymmetries in Online Political Activity (rank 2). All three full PDFs verified with their intended arXiv identifiers. Top-1 was 1/3, Recall@5 was 3/3, coverage and classification were 3/3, and false negatives were 0/3. These three papers test preprints only. A separate reserve URL returned 404 and was excluded.

Three constructed negative PDFs with live lookups produced zero false approvals (0/3). The seven earlier development papers improved from four to five verified identities. Medicine and social sciences gained matches; neural machine translation lost its earlier match; the biology paper remained unresolved. Earlier holdout measurements are not a fresh eight-discipline run of the final grouping adjustment.

## Verification boundaries

The final backend run passed 313 tests with isolated MongoDB enabled. The focused matching run passed 37 tests, the frontend suite passed 20, seven status-label assertions passed, and the production build succeeded. Two genuine FastAPI uploads returned 201, progressed to verified preprint, and retained the same MongoDB result on reopening. Access by another owner returned 404 for both. The upload test used real academic providers, MongoDB and Chroma with test doubles for login, embeddings and Cloudinary. The browser workflow was not repeated in this change.

## Changed files

Production changes cover backend/app/services/{academic_registries,paper_discovery,publication_identity,publication_metadata}.py, backend/app/repositories/papers.py, frontend/src/components/PaperDiscovery.tsx, frontend/src/pages/PapersPage.tsx and frontend/src/utils/publicationStatus.ts. Regression changes cover backend/tests/{test_academic_registries,test_paper_discovery,test_papers,test_publication_identity,test_publication_metadata}.py. The runners and per-case output are in this directory.

The stored JSON includes official sources, queries, ranked records, provenance, PDF status and access failures. Run the opt-in live scripts from backend with PYTHONPATH=. Future queries may return different upstream metadata. No paper-specific production rules were added.
