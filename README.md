# CiteWise

CiteWise is an evidence-backed research workspace for reading academic PDFs, checking answers against source passages, and drafting manuscripts from approved references.

## What you can do

- Manage an owner-scoped PDF library. Upload text-based PDFs, open originals, inspect extracted passages, and review publication records.
- Ask questions about one PDF or compare selected papers. Open the cited passages, inspect claim-level evidence, and continue or reopen saved conversations.
- Request question suggestions. When external research is allowed and Tavily is configured, CiteWise shows external results separately from evidence in the selected PDF.
- Start a Research Studio project from a topic or use a reference paper as a structural guide. Review sources, compare the literature, draft or refine sections, and inspect the evidence before exporting.
- Export manuscripts as Word, LaTeX, BibTeX, Markdown, or a source archive. PDF export requires the configured LaTeX compiler. Final export availability depends on the existing review and verification checks.

The production workspace currently restricts model-assisted Research and Research Studio to administrators. The hosted pilot uses Ollama with `qwen3:4b-instruct` for Research and `deepseek-r1:8b` for Studio. Local installs configure those workflows independently.

## Architecture

| Component | Role |
| --- | --- |
| React, TypeScript and Vite | Library, Research, Studio and account screens |
| FastAPI | Authentication, owner-scoped APIs, PDF processing, retrieval, verification and export |
| MongoDB | Accounts, revocable sessions, paper metadata, conversations, projects and writing checkpoints |
| PyMuPDF, MiniLM and ChromaDB | Page-aware extraction, local embeddings and passage retrieval |
| Cloudinary | Authenticated original PDF storage in regular deployments |
| Ollama and Tavily | Configurable inference and optional external literature retrieval |

Research retrieves source passages before drafting. CiteWise checks generated claims against their cited sources and can return partial support or insufficient evidence. Studio saves work as writing advances so completed sections can be reopened.

## Run locally

Use Python 3.13, Node.js 22.12 or newer with npm, MongoDB, a Cloudinary account with PDF upload access, and a Google OAuth web client ID.

1. Copy [backend/.env.example](backend/.env.example) to `backend/.env`. Set the MongoDB URI, JWT secret, Cloudinary settings, Google client ID and allowed web origin. Copy [frontend/.env.example](frontend/.env.example) to `frontend/.env` and set the matching public Google client ID. Keep credentials in the backend environment.
2. Start the backend.

   ```bash
   cd backend
   python3.13 -m venv .venv313
   .venv313/bin/pip install -r requirements.txt
   .venv313/bin/uvicorn app.main:app --reload
   ```

3. Start the frontend in a separate terminal.

   ```bash
   cd frontend
   npm ci
   npm run dev
   ```

4. Open the URL Vite prints, normally `http://localhost:5173`. If it selects a different port, update `ALLOWED_ORIGINS` in the backend environment and restart FastAPI.
5. For local inference, start Ollama with your installed models. Set `RESEARCH_QA_PROVIDER=ollama` and `RESEARCH_QA_OLLAMA_MODEL` for Research. Enable Studio separately with `STUDIO_OLLAMA_ENABLED=true`. On this branch, Studio's local adapter expects `deepseek-r1:8b` on port 11434. Set `TAVILY_API_KEY` only if you want external retrieval.

See the [backend configuration](backend/README.md), [frontend guide](frontend/README.md) and [deployment guide](deploy/README.md) for details. The public repository and the production pilot may run different revisions.

## Checks

From `backend/`, run `.venv313/bin/python -m unittest discover -s tests -v`. From `frontend/`, run `npm test` and `npm run build`.

## Current limits

- PDF processing requires selectable text. Scanned-only documents need OCR before upload.
- The upload endpoint processes files within the request. Manuscript writing uses a separate checkpointed worker.
- Q&A quality varies by evidence and model. Exact citations help readers check an answer, and verification can reject a correct paraphrase or leave part of a question unanswered. External snippets do not establish what a selected PDF says.
- Retrieval metrics such as Hit@5 measure whether relevant pages were found. Assess answer correctness and claim support separately.
- Manuscripts and publication checks need human review before submission.

PaperOrchestra adaptations include their [license](backend/app/vendor/paper_orchestra/LICENSE) and [attribution notice](backend/app/vendor/paper_orchestra/NOTICE).
