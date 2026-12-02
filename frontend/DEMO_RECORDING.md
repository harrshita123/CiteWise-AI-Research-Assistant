# CiteWise recording demo

The recording build uses the dedicated Vercel project `citewise-mentor-demo` and the public alias
`citewise-research-demo.vercel.app`. The worktree starts from the existing
`origin/citewise-hosted-demo` build. The demo uses CiteWise's shared brand, icons, theme, and color
palette. The entry avoids remote session initialization. Research Q&A and Studio are separate
lazy-loaded JavaScript chunks. Only the selected scenario JSON is downloaded, and its URL is
stable for browser caching. The sample PDF downloads when opened. There is no backend, network
authentication, LLM, or database behind this recording build.

## Provenance and limits

- The Q&A sample and cited excerpts come from the checked-in Neves et al. (2022) fixture. The license and attribution ship with its PDF.
- The Start New Research walkthrough replays the saved local social-media narrative review. The similar-paper entry leads into the saved RAG review through a relevant source from that review's source set. The RAG review was originally validated through Start New Research. This demo reuses its manuscript and source evidence without claiming a separate writing run.
- The two Studio data files contain allowlisted public-source metadata, saved text, supporting excerpts, and verification records. Account IDs, API keys, signed grants, and private storage URLs are excluded.
- An arbitrary topic opens a manual brief. A local PDF selection can launch the prepared example. The browser does not analyze, retain, or send that PDF. A demo project is stored in the same browser profile and is not synchronized across devices.
- Evidence badges count the saved assessments for claims still present in the section and cited to approved sources. Replays cover saved regeneration and available revision records. Other section actions can show saved evidence or explain when a validated replay is unavailable.
- Markdown is assembled from the visible saved draft and its eligible claim citations. RAG PDF, DOCX, LaTeX, BibTeX and source archive and the social DOCX are fixed validation exports. Format or manuscript edits affect Markdown only. The Review screen shows a source-selection diagram derived from saved counts. There are no approved research figure attachments in these two demo fixtures.

## Build and recording

From `frontend`, run `npm ci`, `npm test`, and `npm run build`. Use `npm run preview`
to serve the tested static output locally. Deploy only `frontend/dist` to the existing
demo project. Direct page navigations to the Workspace routes need an SPA fallback.
Keep the previous Vercel deployment available for rollback.

1. Open the demo and enter the browser workspace.
2. Show Dashboard and Library, then ask how the authors simulated each experiment.
3. Open the page 2 citation.
4. Choose Start New Research and begin the social-media example. Edit the objective and approve the research direction.
5. Replay the manuscript, select Introduction, open the coverage badge, and review a statement. Show regenerate and restore on a section with a saved draft.
6. Open Review & Export, inspect References and the source-selection diagram, then download Markdown.
7. Choose Write Similar Research Paper, select the RAG reference from Library, and replay the second manuscript. Download its saved PDF.
8. Refresh to show restored state and switch themes.
