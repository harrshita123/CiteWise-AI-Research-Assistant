# CiteWise recording build

The recording build uses a read-only snapshot of the actual frontend at main `7994d70`, including its
in-progress frontend changes as captured December 2, 2026. It runs the shared App routes, workspace,
Dashboard, Library, Research, Studio wizard, editor, confidence calculations, and review screens.
The previous demo-only React pages and styles are removed. Product CSS and the same Latin fonts
are used, with self-hosted fonts, a small demo notice and reset action. Route chunks load as needed.

The regular app uses the live HTTP transport. Build with `npm run build` on this demo branch to
select the recording transport. It implements the existing JSON/response contracts, uses static
fixtures and browser storage, and rejects unsupported routes without making a real API request.
Direct PDF links resolve only to bundled documents or a local availability notice. Use the
standard `npm run preview` to verify `dist`. Deploy this output only to `citewise-mentor-demo`
after authorization.

To refresh the UI snapshot, take a consistent copy of the actual frontend, preserve the recording
hooks in App, WorkspaceLayout, DemoEntry, telemetry, papersApi and Studio exports, and run the
browser comparisons again. Keep fixture-only behavior in the adapter. The demo does not share
a live checkout with the product or its backend.

## Prepared content and limits

- The Library includes the CC BY PLOS ONE research reliability paper and two CC BY Behavioral Sciences
  PDFs. The adapter admits uploads only when their SHA-256 digest matches a bundled PDF. Several
  additional Studio sources have recorded excerpts and citation metadata without a bundled full PDF.
- Q&A matches prepared questions exactly after normalization. It includes comparisons, methodology,
  limitations, a numerical result from PDF page 14, an external-source disagreement fixture and
  a context-matched follow-up. Unlisted questions return an explicit limitation.
- The RAG manuscript has 13 populated sections and four saved verified references. The current
  readiness component still flags claims that require attention. The social-media manuscript is
  an incomplete draft and remains labeled accordingly. The RAG snapshot is made available through
  both entry workflows. Its saved manuscript was originally generated in a new-research run.
- Sections, claims, source IDs and revision history flow through the real Studio editor and the
  versioned browser store. The adapter supports writing from saved sections, cancel and resume,
  exact-match review, regeneration and expansion using saved evidence. Excerpts or actions
  without a validated outcome receive a limitation, including live corrections and semantic rewrites.
- The review screen uses actual claim-based readiness, publication verification, and deterministic
  source-count and literature-table suggestions. It displays no invented figure assets.
- Markdown includes citations from the current approved, verified claim mappings and is labeled draft.
  PDF, DOCX, LaTeX, BibTeX and source archive are fixed prepared RAG files. The social-media project
  has a prepared DOCX. The original-file option discloses that custom style, publication formats,
  manuscript edits and visual attachments are outside those artifacts.

## Recording sequence

1. Enter Demo Mode, then open Dashboard and the Neves PDF in Library.
2. Ask “How many published findings were used per simulation?” and open its page 14 citation.
3. In Studio click Start New Research, enter the exact prepared topic “Retrieval-augmented generation
   for reducing factual errors in large language models”, and analyze the brief.
4. Approve the recommended source set and replay the full manuscript. Cancel and resume if desired.
5. Open the Abstract or Conclusion evidence popover and show the denominators in the real confidence UI.
6. Open Review & Export, inspect the references and saved gaps, then download Markdown or the saved PDF.
7. From Library open Write Similar Research Paper on the Neves paper and choose the prepared RAG direction.
8. Refresh a project and switch themes. Reset demo restores the original fixtures.
