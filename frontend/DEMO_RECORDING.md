# CiteWise recording demo

Build the isolated recording branch with `npm ci && npm run build` from this directory, then run
`npm run preview`. This uses the actual frontend snapshot, a fail-closed local API adapter,
bundled PDFs, and versioned browser storage. The Reset demo control clears the recording workspace.
Deploy only the generated static output to the existing Vercel demo project `citewise-mentor-demo`.

## Recording path

1. Open the demo workspace. In Library, open the Neves et al. paper and select Ask this paper.
2. Ask “How many published findings were used per simulation?” and open the page 14 evidence.
   Two other prepared choices are “How did the authors simulate each experiment?” and
   “How were continuous and dichotomous effects modeled differently?”
3. In Research Studio, select Start New Research and enter “Retrieval-augmented generation for
   reducing factual errors in large language models”. Analyze the topic, continue to Research,
   approve the prepared sources and generate the manuscript in Write.
4. Open a section evidence popover, then visit Review & Export. The manuscript has 13 sections,
   four verified references and a literature comparison table.
5. In Library, open “Effects of Social Media Use on Youth and Adolescent Mental Health:
   A Scoping Review of Reviews”. Choose Write Similar Research Paper and Use This Topic.
   The prepared comparative narrative review has 12 sections and two verified references.
6. Download a PDF and Markdown from each project. Both also offer DOCX, LaTeX, BibTeX and a
   source archive. Edited text is included in Markdown. Other formats offer the prepared
   original when manuscript content, disclosure, citation style or accepted visuals change.

Both manuscripts use offline editorial review records. The percentages are calculated by the
product's confidence code from those records. The adolescent mental-health citations point to
the original bundled publisher PDFs. The RAG manuscript uses retained passages and previously
verified identities, including two preprints. The manuscript review is distinct from the
author-review confirmation, which remains available to the recorder.

Source-selection diagram suggestions and accepted literature comparison tables use project
records. Creating new figure files, open-ended LLM actions and processing arbitrary new
documents are outside the recording dataset.

## Regenerating export artifacts

Run `render-recording-exports.py` with the backend virtual environment, backend directory on
`PYTHONPATH`, and local pdfLaTeX and BibTeX available. The script uses the real backend
formatters without starting a server or calling providers. The recorded LaTeX bibliography
uses citation order so its numbering agrees with the DOCX and Markdown.
