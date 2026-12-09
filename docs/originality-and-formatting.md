# Originality review, automatic revision and publication formatting

This document describes how Research Studio checks a generated manuscript for textual overlap with its sources,
revises affected sections automatically within a bounded budget, and typesets the verified manuscript with the IEEE
Conference or Springer LNCS template. It describes the implementation on the `feature/originality-formatting`
branch.

## Workflow

```mermaid
flowchart TD
    A[Topic or reference paper] --> B[Understand]
    B --> C[Discover and approve sources]
    C --> D[Verify publications, index full text]
    D --> E[Literature matrix and outline]
    E --> F[Generate full manuscript]
    F --> G[Batched evidence verification]
    G --> H[References]
    H --> I{Originality check<br/>deterministic, no model}
    I -- no unresolved issues --> M[Format: IEEE or LNCS]
    I -- human review only --> R[Author reviews matches]
    I -- revision required --> J{Attempts left and<br/>budget available?}
    J -- no --> R
    J -- yes --> K[Return to literature review<br/>for affected sections]
    K --> L[Revise matched generated passages]
    L --> G2[Verify new statements]
    G2 --> H2[References]
    H2 --> I
    R --> M
    M --> N[Compile in sandbox and validate]
    N --> O[Review and export]
```

Everything from **Generate full manuscript** to the final originality check runs as one orchestrator job
(`backend/app/services/orchestra_runs.py`). The check appends the revision stages to the same job, so progress,
cancellation, resume, model accounting and the version fence work as they already do for writing.

## Logical agents and where they live

| Responsibility | Implementation | Model use |
| --- | --- | --- |
| Research understanding, discovery, literature review, outline, section writing, refinement, evidence verification | Existing Studio services and `orchestra_runs.py` stages | As before |
| Plagiarism detection | `services/originality.py` (matching, classification, metrics, policy) and `services/originality_corpus.py` (corpus) | None |
| Originality revision coordinator | `originality_step` and `originality_literature` in `orchestra_runs.py` | Only passage synthesis and evidence verification |
| Research paper formatting | `services/publication_templates.py` (registry, canonical manuscript, LaTeX, validation) and `services/formatting_service.py` | None |
| Final validation and export | `orchestra_compiler.compile_pdf_with_log`, `routers/formatting.py`, `routers/orchestra.py` export | None |

## Comparison corpus

The corpus contains only text CiteWise already holds lawfully for the project owner:

* the indexed full text (Chroma chunks with page numbers) of approved sources and of the reference paper;
* the abstract of an approved discovery record when no full text is indexed;
* earlier sections of the same manuscript, for repeated content.

Nothing is fetched for the check, no other user's documents are read, and no manuscript text is sent to an external
service. The report lists which sources were compared on full text, which only on an abstract, and which could not
be compared and why. When no source text is available the status is **Insufficient source coverage**, never 0%.

## Detection

1. **Preprocessing.** Unicode normalisation, ligatures, soft hyphens and PDF line-break hyphenation are repaired in
   source text. Manuscript tokens keep their character offsets in the original text, so the interface highlights
   exactly the matched words. Sentences (abbreviation-aware), paragraphs, quotation marks, citation markers and
   section roles (References and Keywords are excluded) are identified.
2. **Exact matching.** Word 5-gram hashes; winnowing (window 4) selects document fingerprints that pick candidate
   documents, and a full 5-gram index aligns maximal common spans. Spans shorter than the policy minimum (8 words
   by default) are not treated as copying.
3. **Near-duplicates.** Candidate source sentences sharing word trigrams are scored by trigram Jaccard and TF-IDF
   cosine (smoothed IDF). A sentence is a near-duplicate at Jaccard >= 0.5, or Jaccard >= 0.3 with cosine >= 0.7.
4. **Similar meaning.** Remaining sentences with moderate lexical overlap are compared with the local MiniLM
   embedding model (cosine >= 0.86). These are indicators only and never enter the similarity percentage.

### Classification

| Category | Rule (deterministic) | Counts towards adjusted similarity |
| --- | --- | --- |
| Exact textual overlap | Exact span, not attributed to the matched source | Yes, high severity |
| Cited but excessively copied | Exact span, attributed to the matched source | Yes, medium severity |
| Near-duplicate passage | Near-duplicate, attributed | Yes, medium |
| Missing attribution | Near-duplicate or quoted text without attribution to the source | Yes, high |
| Properly attributed quotation | At least 80% inside quotation marks and attributed | No |
| Standard scientific terminology | Span with at most two content words or a known boilerplate phrase | No |
| Bibliographic or template overlap | References section, or a source named by its own title | No |
| Mathematical expression | Mostly single symbols and numbers with operators | No |
| Repeated manuscript content | Span repeated from an earlier section | Reported separately |
| Potentially overly close paraphrase / requires human review | Similar-meaning indicator, attributed / unattributed | No |

Attribution comes from the stored claim-to-source mappings (the manuscript text has no citation markers) and from
inline citation markers. A citation never makes verbatim copying acceptable: cited copies still require revision.

## Similarity metrics

Similarity = unique matched eligible manuscript words / total eligible manuscript words x 100.

* Overlapping spans are merged before counting, so one passage matched by several sources counts once.
* *Raw* counts every exact and near-duplicate match. *Adjusted* ("Textual similarity" in the interface) removes the
  permitted categories and matches a reviewer dismissed with a recorded reason.
* Exact-match similarity is reported separately; semantic indicators are counts, never percentages.
* Every figure is shown with its numerator and denominator.

## Review policy

`EXAMPLE_POLICY` in `services/originality.py` is an explicitly labelled example ("Not an IEEE, Springer or university
rule"): review at 15% adjusted similarity overall or 25% in one section, minimum span 8 words, high severity for
uncited copies and missing attribution, quotation, bibliography and terminology exclusions, at most three automatic
revisions, and 50% full-text coverage for a complete check. A project can override values within bounds
(`project.originalityPolicy`). Any substantial uncited copied passage requires attention whatever the percentage.

States: Not checked, Preparing comparison corpus, Checking similarity, Reviewing matched passages, Revision required,
Regenerating manuscript, Rechecking, No unresolved issues detected under selected policy, Human review required,
Insufficient source coverage, Check failed or unavailable.

## Automatic revision

Automatic revision is off in the stable release (`ORCHESTRA_AUTOMATIC_ORIGINALITY_REVISION_ENABLED=false`, the
default). The originality check then only reports; the author revises flagged passages and claims as described below.
With the setting enabled, the following loop runs.

When the policy calls for revision, CiteWise returns to the literature and reassesses the outline. The original manuscript version is saved first. Current approved comparisons and the passages behind supported claims are reused.

For each affected section, the orchestrator can propose a replacement for one matched paragraph at a time. A paragraph qualifies when its wording can be traced entirely to verified generated claims. Claim records carry the original finding, source identifier, page where available, quantities, units, and method names. The model sees the target paragraph, adjacent context, and the evidence behind the findings.

CiteWise verifies the replacement's individual assertions on a working copy, checks claim and source preservation, and applies the section quality gate. The proposal must also reduce eligible matched words against the same corpus without increasing unresolved or high-severity matches. Only then does CiteWise save the changed paragraph. Other text remains intact. Rejected proposals remain outside the saved manuscript.

After each attempt, CiteWise rebuilds references and rechecks the complete manuscript. It skips an unchanged passage that already failed in the run and can move on to another eligible passage within the existing attempt and request budgets. Remaining matches go to the author when automated work stops.

## Scientific claim review and author-approved corrections

Scientific issues are separate from similarity matches. Whenever a report needs revision, CiteWise runs the
deterministic evidence preflight on the claims behind flagged passages (at most 24, no model call). This happens both in
the revision run and in a standalone originality check, so a review-only release records issues too. A claim the
preflight cannot tie to its approved source becomes an open issue in `project.scientificReview`, with its rules and up
to two exact passages. The preflight qualifies a claim for review; it is not a semantic verdict. Automatic revision
skips passages whose claims have an open issue, so the same invalid claim is never rewritten for similarity.

The author can resolve an issue in these ways:

1. **Correct the claim.** The author rewrites the statement, chooses one of the project's approved, indexed sources,
   asks CiteWise for supporting passages (the indexed passages of that source, ranked against the new wording, with
   their PDF pages) and picks the passage the statement rests on. *Check against the passage* runs the deterministic
   evidence rules on that exact passage and shows the current and resulting section side by side; nothing is saved.
   A wording that fails is shown with the rules it failed and can be edited or discarded. *Apply correction* repeats
   the check, re-checks the project version, the claim hash and the exact section text, then saves a new manuscript
   version: the previous section stays in the section history, the claim now cites the chosen source and passage, the
   audit records before and after text, citations, the rules and the method (`author_edit`), and a fresh similarity
   report runs. The result is labelled as an author correction that passed the evidence rules, **not** as an
   independent scientific review. A failed attempt to apply is kept in the audit; checking a draft is not.
2. **Keep the claim as checked.** The author records a note of what they checked in the source. The note and decision
   are kept in the audit and presented as the author's acknowledgement, not as verification.
3. **Propose a correction (experimental, off by default).** With `ORCHESTRA_AI_CLAIM_CORRECTION_ENABLED=true`, the
   `claim_correction` run looks only in the claim's own approved source. When no passage qualifies, it abstains
   without a model call. Otherwise it makes one bounded revise call that follows the source's attribution; the verifier
   and the same evidence rules must accept the proposal, and it waits for the author's approval with the same
   stale-version checks and audit as a manual correction. A rejected, abstained or unsupported attempt is not proposed
   again for the same claim wording and evidence. With the setting off, the route refuses the task and the button is
   hidden.

The same correction form is offered from a similarity match: **Reword this statement** opens it for the generated,
cited statement behind the match, so overlapping wording is rewritten by the author against the cited passage rather
than dismissed. Author-written text is never offered for correction.

A similarity decision (resolve or dismiss a match) never changes a scientific issue. Final formatting and the
submission PDF download stay blocked while any scientific issue is open, even when the similarity report is clear.
Browser saves cannot change `scientificReview` or `corrections`; the server keeps its own copy.

## Publication formatting

For IEEE Conference, accepted figures can be set to single-column or full-page width. Springer LNCS uses its single-column layout. A width or author-metadata edit marks the preview out of date until the revised PDF is compiled.

`services/publication_templates.py` holds the registry. Each profile records its identifier, publisher, publication
type, template version, official source, document class, column layout, citation and bibliography styles, author
fields, figure and table rules and required fields.

| Profile | Files (vendored unmodified) | Licence |
| --- | --- | --- |
| IEEE Conference | `IEEEtran.cls` V1.8b, `IEEEtran.bst` 1.14 | LPPL 1.3 |
| Springer LNCS | `llncs.cls` v2.26, `splncs04.bst`, plus `aliascnt.sty` 1.7 that llncs needs | CC BY 4.0 (llncs), LPPL 1.3c (aliascnt) |

All templates render one canonical manuscript built from the saved project: title, authors and affiliations (only
what the author entered), abstract, keywords, body sections, accepted tables, figures, citations from stored claim
mappings, references from validated metadata, acknowledgements and disclosures. Switching templates makes no model
call; the formatted artifact is cached by manuscript revision, template, options and TeX image.

Compilation uses the existing container sandbox: no network, read-only root, all capabilities dropped,
no-new-privileges, PID, memory, CPU, file-size and 40-second limits, `-no-shell-escape`, and every manuscript string
escaped (backslashes become `\textbackslash{}`), so manuscript text cannot run TeX commands.

Validation separates **blocking** problems (missing required metadata in a final check, invalid email or ORCID,
compile failure, undefined citations or cross-references, a float too large for the page, missing images, a measured
column layout or page size that differs from the template, an exceeded page limit) from **advisories** (overfull
lines, a shortened running title, recommended fields). The column layout is measured on the compiled PDF.
"Template validation completed" appears only for a final check whose checks all passed; a draft check says so.

Content is never dropped to fit a page. Tables taller or wider than one float become a `longtable` in Springer LNCS
and continuation floats ("Table N (continued)") in IEEE, with every row kept; figures are bounded to the text
width and three quarters of the text height; display equations wider than the column are scaled down only when
they would overflow. Cyrillic author names and titles are typeset as letters (T2A, loaded only when the document
contains Cyrillic); other scripts outside Latin, Greek symbols and common punctuation still print as visible
`[U+xxxx]` markers rather than failing the compile.

DOCX is not offered as IEEE or LNCS because no validated Word template is bundled. Every export and preview carries
the manuscript revision it was rendered from; downloading a preview after the manuscript changed is refused.

## API

| Route | Purpose |
| --- | --- |
| `GET /api/v1/studio/projects/originality/policy` | The example policy, limits and status labels |
| `GET/POST /api/v1/studio/projects/{id}/originality` | Latest report / run the check (cached when nothing changed) |
| `GET /api/v1/studio/projects/{id}/originality/history` | Report history with attempts and metrics |
| `POST /api/v1/studio/projects/{id}/originality/{report}/matches/{match}` | Resolve, dismiss (reason required) or reopen a match |
| `POST /api/v1/studio/projects/{id}/orchestra/runs` with `task: originality_revision` | Run the bounded revision loop (only with automatic revision enabled) |
| `POST /api/v1/studio/projects/{id}/scientific-issues/{issue}/evidence` | Supporting passages for a new wording, from one approved source |
| `POST /api/v1/studio/projects/{id}/scientific-issues/{issue}/correction` | Check (`apply: false`) or apply an author correction for a flagged claim |
| `POST /api/v1/studio/projects/{id}/claims/{claim}/evidence` | Supporting passages for rewording a generated, cited statement |
| `POST /api/v1/studio/projects/{id}/claims/{claim}/correction` | Check or apply an author rewording of that statement |
| `POST /api/v1/studio/projects/{id}/orchestra/runs` with `task: claim_correction` | Experimental: propose a correction (409 unless `ORCHESTRA_AI_CLAIM_CORRECTION_ENABLED=true`) |
| `POST /api/v1/studio/projects/{id}/orchestra/runs/{run}/review` | Approve (apply) or reject a correction proposal |
| `POST /api/v1/studio/projects/{id}/scientific-issues/{issue}` | Keep a flagged claim after checking it (note required) |
| `GET /api/v1/studio/projects/publication-templates` | Template registry |
| `GET/POST /api/v1/studio/projects/{id}/format` | Latest formatted artifact / format and validate |
| `GET /api/v1/studio/projects/{id}/format/{artifact}/pdf` | The compiled preview (`?download=1` refuses outdated documents) |

All routes require a session and filter every read and write by owner.

## Persistence

* `originality_reports` (new, owner-scoped): manuscript revision and fingerprint, corpus fingerprint, policy and
  algorithm version, metrics, matches with source references, review decisions, coverage, status, timings.
* Revision runs reuse `orchestra_runs`: stages, attempts, per-stage artifacts (similarity before and after, affected
  and regenerated sections, model usage), checkpoints and errors.
* `formatting_artifacts` (new, owner-scoped): manuscript revision, template and version, options, author metadata
  snapshot, validation, measurements and the compiled PDF.
* The project stores `originality` (latest state) and `publication` (author-entered metadata). Both are optional
  fields; no migration is needed.
* The server-owned project fields `scientificReview` (issues and their status) and `corrections` (bounded audit of
  applied, rejected, abstained and author-confirmed corrections) are optional. Older projects need no migration.

## Logging

Events: `ORIGINALITY_CHECK_STARTED`, `COMPARISON_CORPUS_READY`, `EXACT_MATCH_CHECK_COMPLETED`,
`SEMANTIC_MATCH_CHECK_COMPLETED`, `ORIGINALITY_REPORT_COMPLETED`, `ORIGINALITY_REVISION_REQUIRED`,
`LITERATURE_REVIEW_RESTARTED`, `MANUSCRIPT_SECTION_REGENERATED`, `EVIDENCE_RECHECK_COMPLETED`,
`ORIGINALITY_RECHECK_COMPLETED`, `REVISION_LIMIT_REACHED`, `PUBLICATION_TEMPLATE_SELECTED`,
`MANUSCRIPT_RENDER_STARTED`, `PDF_COMPILATION_COMPLETED`, `FORMAT_VALIDATION_COMPLETED`, `EXPORT_COMPLETED`. They
carry identifiers, counts, metrics, durations, cache outcomes and model-call counts, never manuscript or source text.

## Measured results (8 December 2026, isolated test database)

Deterministic check on four manuscripts written earlier by the local writer (Ollama deepseek-r1:8b), compared with
each project's own indexed sources. No model calls; 0.7 to 1.4 s per check on a MacBook Air M3.

| Project | Eligible words | Adjusted similarity | Main categories | Sources compared |
| --- | --- | --- | --- | --- |
| Pedometer walking interventions | 1,536 | 12.1% | 19 cited copies, 4 uncited copies | 6 full text, 1 abstract |
| Urban green spaces and heat | 1,700 | 27.6% | 23 cited copies, 4 uncited, 3 near-duplicates | 9 full text, 1 abstract |
| Sleep deprivation and working memory | 1,247 | 31.5% | 16 cited copies, 4 uncited; one section 100% copied | 11 full text, 1 abstract |
| Parameter-efficient adaptation | 785 | 13.2% | 18 cited copies, 13 uncited | 15 full text, 1 abstract, 1 unavailable |

Spot checks confirmed the exact matches are genuine reuse (for example, 30-word source sentences reproduced
verbatim). One false positive class (a source named by its own title) was found and is now bibliographic.

Live automatic revision (one attempt allowed) on a copy of the parameter-efficient adaptation project:

| Run | Model calls | Duration | Similarity before -> after | Open issues | Notes |
| --- | --- | --- | --- | --- | --- |
| 1 (before the restore fix) | 9 | 5.5 min | 13.2% -> 1.9% | 35 -> 6 | Misleading: verification emptied the regenerated Introduction (283 -> 0 words) |
| 2 (with the restore fix) | 9 | 4.9 min | 13.2% -> 8.7% (785 -> 721 words) | 35 -> 16 | Introduction restored and sent to the author; attempt limit reached, human review requested |

The rewrites reduced copying but also weakened support in one section (Existing Methods: 5 supported and 1 partly
supported statement before; 1 supported and 3 partly supported after) and shortened the Abstract (101 -> 64 words).
With the 8B local writer the loop is useful for removing verbatim reuse, but its output needs author review.

## Limitations

* The corpus is limited to the project's own accessible sources. Overlap with literature the project never indexed
  is not detected, and the report says which sources were compared.
* Thresholds for near-duplicates and similar meaning are heuristics checked against hand-written cases, not a
  calibrated benchmark. Similar-meaning matches are labelled as indicators for human judgement.
* Ambiguous matches are labelled for human review rather than sent to a model.
* Revision quality depends on the writing model; a rewritten section can still overlap and is rechecked.
* Formatting follows the publisher's template files; it is not a publisher compliance certification.
* The evidence rules that accept a correction are deterministic and lexical: they check that the statement keeps the
  passage's methods, named terms, values, units, populations and qualifications. They do not judge meaning, so a
  correction that passes still needs the author's scientific judgement, and the interface says so.
* Disclosure statements, author names and affiliations are only what the author enters; CiteWise never fills them.

### Targeted local replay

The baseline replay used the saved 785-word manuscript and verified that its manuscript and comparison-corpus
fingerprints matched the archived 13.2% report. All proposals were evaluated against a disposable copy.

| Public-paper fixture | Similarity before and after | Open issues before and after | Checked claims in target | Accepted / rejected | Local calls | Time |
| --- | --- | --- | --- | --- | --- | --- |
| Parameter-efficient adaptation | 13.2% → 13.2% | 35 → 35 | 3 | 0 / 1 | 2 | 46.1 s |
| Independent urban heat literature review | 27.6% → 27.6% | 46 → 46 | 3 | 0 / 1 | 1 | 16.6 s |

The first candidate reached the originality comparison but did not improve the matched text enough to pass it. The
second proposal was incomplete. Both original passages, their claim mappings, and the rest of each manuscript stayed
unchanged. No paid inference was used. These checks demonstrate safe rejection. Improvement on representative
evidence-dense passages remains a release gate.

### Focused revision follow-up

The follow-up reused the same frozen manuscripts and comparison corpora. Each request targeted one verified
claim and supplied the matched wording and approved evidence. Restructuring a sentence still requires the
existing evidence, claim preservation, and originality checks to pass before saving.

| Public-paper fixture | Saved similarity | Saved open issues | Accepted / rejected | Local calls | Time | Candidate outcome |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| Parameter-efficient adaptation | 13.2% → 13.2% | 35 → 35 | 0 / 1 | 2 | 28.4 s | The replacement failed full evidence verification. |
| Independent urban heat literature review | 27.6% → 27.6% | 46 → 46 | 0 / 1 | 2 | 29.8 s | The replacement preserved its claim, then increased open or high-severity issues. |

The saved claims and citations were preserved in both manuscripts. The second replay progressed further than
the previous incomplete proposal. Two replays provide evidence about these passages and leave automatic
originality improvement unvalidated for release.

The historical backend count came from unittest collection. The rerun at `14ffc98` collected 935 tests,
including 49 skipped, for 886 passing. The prior draft head at `e6e0359` collected 937 with the same 49
skips, for 888 passing. This follow-up collected 940, with 891 passing and 49 skipped.

### Local revision writer comparison

Qwen3 4B Instruct replaced only the proposal writer in this replay. The manuscripts, evidence fingerprints,
selected claims, originality policies, and all acceptance gates were held fixed. DeepSeek R1 8B remained
the verifier where a proposal qualified for verification.

| Fixture | Proposal writer | Saved similarity | Open issues | Accepted / rejected | Calls | Wall time | Proposal outcome |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| Parameter-efficient adaptation | DeepSeek R1 8B | 13.2% → 13.2% | 35 → 35 | 0 / 1 | 2 | 28.4 s | Failed full evidence verification. |
| Parameter-efficient adaptation | Qwen3 4B Instruct | 13.2% → 13.2% | 35 → 35 | 0 / 1 | 1 | 14.5 s | Returned no proposed sentence and reported one evidence gap. |
| Urban heat literature review | DeepSeek R1 8B | 27.6% → 27.6% | 46 → 46 | 0 / 1 | 2 | 29.8 s | Preserved the targeted claim, then increased open or high-severity issues. |
| Urban heat literature review | Qwen3 4B Instruct | 27.6% → 27.6% | 46 → 46 | 0 / 1 | 1 | 4.6 s | The one proposed sentence was filtered by manuscript validation before verification. |

Each case targeted one supported abstract claim with one approved excerpt. The saved claims, values, methods,
qualifications and citation mappings remained intact. Neither Qwen proposal reached evidence verification,
so the shorter elapsed times reflect earlier rejection. The exact manuscript-filter predicate for the Qwen
urban heat draft was unavailable in the retained replay metrics. The results did not qualify Qwen for separate
revision routing. Both initial writing and revision retained their existing providers and evidence controls.

The adaptation excerpt contained both recorded numerical values but did not contain all of the claim's detected
method terms as written. That identifies a context gap worth checking against the approved paper before another
writer comparison. The urban heat excerpt contained the detected method terminology and had proposition overlap.
Those offline checks do not establish that either excerpt entails every part of the claim.

Initial writing already builds a structured evidence plan, groups related findings, records cited source IDs,
and checks sentences and claims before manuscript review. The local writer receives study-design and scope
guidance and a ledger of points already covered. The originality review remains necessary for the finished text.

### Evidence-completeness follow-up

The preflight checks the exact excerpt sent to the reviser against the recorded finding, numbers and units,
named methods, conditions, scope, qualifications, and attribution. If the stored excerpt has a gap,
the worker checks nearby chunks and then ranks passages from the same approved paper. It records
the remaining gap and stops before inference if no single citable window qualifies. The existing
claim verification and originality acceptance criteria still apply to proposals.

| Frozen fixture | Saved similarity | Open issues | Preflight outcome | New inference calls |
| --- | ---: | ---: | --- | ---: |
| Parameter-efficient adaptation | 13.2% | 35 | The stored excerpt lacked the method and task names. No qualifying 850-character window was found in the bounded lookup or the offline audit of all 51 indexed chunks. | 0 |
| Urban heat literature review | 27.6% | 46 | The stored excerpt passed preflight. | 0 |

Revision results now record the validation stage, rule, affected claim, and failure flags without
manuscript text. The historical Qwen urban heat proposal was unavailable, so its exact rejection
rule remains unknown. A regression test reproduces a separate defect in comparative sections:
an isolated replacement was required to contain two sources even when an unchanged, verified
claim retained the second source. The check now accounts for that retained claim.

Initial drafting flags substantial exact matches against offered passages and preserves attributed
quotations. These flags are advisory while evidence is assessed. The full manuscript originality
check remains the acceptance gate, so substantial overlap cannot be cleared by flagging it alone.

The Qwen2.5 14B comparison remains pending. The Ollama manifest totals 8,988,124,069 bytes,
and local free storage fluctuated around the weight size with existing swap usage. No weights were
downloaded and no model route was activated.

For a separate release option, set `ORCHESTRA_AUTOMATIC_ORIGINALITY_REVISION_ENABLED=false`
only after approval. This keeps detection, author review, and publication formatting available,
preserves the final originality check for release-ready PDFs, and skips automatic revision stages
already queued. The default preserves the current configuration.

### Complementary passages and the adaptation source audit

An indexed evidence bundle can now span pages when separate assertions link to the same explicit
experiment in one approved paper. Each assertion carries its own passage and location. The
preflight rejects cross-study combinations, mismatched experiment labels, and detected conflicting
values. Unlabelled or ambiguous relationships stay in author review. The existing verifier and
scientific preservation checks still govern acceptance.

The approved adaptation PDF in the replay matched its archived file hash. The extraction and
index both retained the reference to prefix tuning. The published paper compares several
techniques, and its conclusion attributes the 98–99% result and under-5% parameter figure to
LoRA and QLoRA. It does not present those figures as a Prefix-Tuning table-to-text result.
The original Prefix-Tuning paper evaluates table-to-text and reports a different parameter figure.
Adding its terminology to the saved numerical excerpt would create a cross-study misattribution.
The saved adaptation claim requires author review. [Approved source](https://www.journalpro.ru/pdf-article/?id=15921)
· [Original Prefix-Tuning paper](https://aclanthology.org/2021.acl-long.353/)

| Fixture | Saved similarity | Open issues | New calls | Result |
| --- | ---: | ---: | ---: | --- |
| Parameter-efficient adaptation | 13.2% | 35 | 0 | Required attribution and methodology could not be grounded. |
| Urban heat literature review | 27.6% | 46 | 1 | Qwen3 reported one missing finding and supplied no replacement. The validator stopped before evidence verification. |
| Independent synthetic acoustics fixture | Not scored | Not scored | 0 | Preflight recovered the method on page 2 and the result on page 9. Separate experiment/source IDs and conflicting results were blocked. |
| Independent public audiovisual Stroop paper | Not scored | Not scored | 0 | Extraction kept the 94.8% result on page 7, but the chunk retained the Abstract heading. The experiment link remained unresolved. The check also withheld the audio-only value when presented as the incongruent result. |

The urban heat attempt took 12.6 seconds. No revision was accepted in the live replay.
The saved manuscripts, scientific claims, values, and citations were preserved.
The independent public fixture shows that correctly extracting values is insufficient when the indexed
section boundary loses the experiment label. [Audiovisual Stroop source](https://doi.org/10.1371/journal.pone.0210736)

### Scientific claim review and public evidence regression

When revision preflight finds unsupported findings, it shows the affected statement, the validation
rules that stopped the rewrite, and up to two exact passages from the approved source. For a numerical
claim with a missing method, it also checks a bounded part of that source's index for the same values
with their methodology. The findings stay in the run's audit artifacts. The author can return to Write
to make the correction, then run evidence verification and make a fresh similarity report.

The archived adaptation fixture reproduced **13.2% adjusted textual similarity and 35 open issues**.
The preflight rejected the original attribution with `missing_method_or_named_term` and surfaced
the conclusion on PDF page 15. The approved paper reports 98–99% of full fine-tuning performance
with fewer than 5% of trainable parameters for LoRA and QLoRA. Its table analysis on PDF page 9
specifically reports the values for LoRA with rank 16–32. Li and Liang report comparable performance
using 0.1% of parameters for their separate Prefix-Tuning experiments. The manuscript stayed unchanged
in this replay, with zero model calls and zero accepted revisions.
[Approved PDF](https://www.journalpro.ru/pdf-article/?id=15921) · [Prefix-Tuning](https://aclanthology.org/2021.acl-long.353/)

| Independent public case | Observed result |
| --- | --- |
| Verbatim text with a correct source mapping | Excessive copying still requires review. |
| Quotation carrying a numbered reference from inside the source | Missing attribution still requires review. |
| Method on PDF page 5 and result on page 7 | Experiment 1 remained attached to both passages. The preflight recovered both exact page locators. |
| Audio-only accuracy substituted for the incongruent condition | Rejected as a conflicting condition/value pair. The incongruent result is 94.8% and the audio-only result is 96.9%. |
| Method attributed to a PET study | Rejected for a missing named method. |
| Quotation with a source mapping | Permitted. Adjusted overlap was 0.0%. |
| Unsupported six-month follow-up | Withheld for lack of a supporting finding. |

These cases exercise the deterministic review and evidence preflight, including a replay of the
original Stroop PDF. They do not measure generative model accuracy. The index retains the original
passage, page, section and experiment label separately. Existing indexes remain readable. Inspect
affected PDFs individually before refreshing an existing index.
[Audiovisual Stroop study](https://doi.org/10.1371/journal.pone.0210736)

### Author-approved correction replay (9 December 2026)

The archived adaptation fixture was replayed through the correction step on a copied index. The preflight opened one
scientific issue for the Prefix-Tuning claim and recovered the approved passage on PDF page 15, which attributes 98–99%
of full fine-tuning performance with under 5% of trainable parameters to LoRA and QLoRA. No correction was applied.

| Attempt | Model calls | Result |
| --- | --- | --- |
| Shared revise instruction (Qwen3 4B revises, DeepSeek R1 8B verifies) | 2 (412/100 and 380/29 tokens; 9.6 s and 11.8 s) | Qwen wrote a statement about the claim and the extracts. The verifier marked it `Unsupported` (`negation_mismatch`). Nothing was proposed. |
| Same input, rejection recorded | 2 (same token counts; 8.6 s and 10.7 s) | Same outcome. The rejected text is kept in the run artifact for diagnosis. |
| Correction instruction | 1 (456/65 tokens, 8.1 s) | The revision was filtered before verification. The reason was not yet recorded; every filter reason is recorded now. |

Five local inference calls were used. The workflow abstained safely in every attempt. It has not yet produced an
approved correction for this claim with the local models. The propose, approve, apply, stale and reject paths are
covered by offline tests (`test_claim_correction.py`).

### Stable review-only release validation (9 December 2026)

Isolated test database, local API and browser, automatic revision and AI correction proposals off, no model calls.

**Positive case.** A manuscript on long-term pedometer-based walking interventions, built from verified public sources
(PLOS ONE, NIHR HTA, BMC Public Health, Clinical Interventions in Aging and a Cochrane review). The check found 12.1%
adjusted similarity, 34 open matches (4 high severity) and recorded 3 scientific issues: a statement calling a source
a randomised controlled trial, a trial result attributed without its population and a study named but not described
by the cited passage. Acting as a test author, 22 generated statements were rewritten through the correction form
(26 applied corrections; 4 statements were reworded a second time to reduce overlap), each against an exact indexed
passage. Every wording had to pass the evidence rules before it could be applied; drafts that dropped a method, value,
population or qualification failed and were rewritten. The 3 issues closed as author corrections. The
remaining 10 low-impact matches, all attributed paraphrases or short descriptive terms inside cited statements, were
dismissed with recorded reasons. The recheck reported **no unresolved issues**, 0.0% adjusted similarity. With
clearly labelled test author metadata and disclosure, final validation **passed** for IEEE Conference (4 pages,
two-column) and Springer LNCS (8 pages, single-column, one advisory: shortened running title), and both submission
PDFs downloaded; the browser download is byte-identical to the preview.

**Negative case.** The failed Prefix-Tuning manuscript stays blocked: the check reports 13.2% similarity and 35 open
matches and records its misattributed claim; final formatting is refused for unverified reference metadata; a draft
render carries `missing_authors`, `draft_notice`, `originality_unresolved` and `scientific_review_unresolved` (and the
LNCS disclosure) as blocking issues; `?download=1` returns 409 for both templates while the inline preview stays
available.

**Browser walkthrough** (`frontend/scripts/ui-scientific-review.mjs`, desktop 1440 and mobile 390, light and dark, on
copies of the negative manuscript): detection, source passages, the PDF page link (served as `application/pdf`), a
wording that still misattributes the finding failing and being discarded, a stale apply refused after another session
saved ("Save the latest project version first.", nothing applied), the faithful correction applied with its audit
entry, the originality recheck, and IEEE and LNCS previews with the submission download withheld (409). No console
errors or horizontal overflow in any of the four runs. `frontend/scripts/ui-originality-format.mjs` covers the
positive final download in the same four configurations.
