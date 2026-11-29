# CiteWise frontend

This is the first frontend milestone for CiteWise. It currently includes:

- Public landing page at `/`
- Sign-up page at `/signup`
- Login page at `/login`
- Signed-in home dashboard at `/home`
- Administrator dashboard at `/admin`
- Signed-in paper library and PDF upload at `/papers`
- Research (`/research`) searches one ready paper and displays ranked passages with page numbers. When OpenRouter is configured, it assesses PDF evidence before answering. A sufficient assessment stays PDF-only; a validated partial or no-evidence assessment can search external sources when `TAVILY_API_KEY` is configured on the backend. PDF passages and external links are displayed separately.
- Research shows answers with linked source passages and saves per-answer feedback. The Admin dashboard shows automatic Answer Quality Monitoring.
- Responsive desktop and mobile layouts
- Email and password account creation and login
- Google sign-in for account creation and login
- Session-aware login results and backend-enforced administrator access

Passwords are hashed by the API with Argon2id before storage. Google ID tokens are verified on the server. Both methods create a CiteWise session in an HttpOnly cookie. The paper library uploads one PDF at a time, shows processing results, and previews page-aware chunks after embeddings are saved. Research questions can retrieve passages from one ready paper. The answer flow checks citation IDs against retrieved chunks; real-paper answer quality remains to be evaluated.

The landing page remains public for first-time visitors. After sign-up or login, the browser opens `/home`. The dashboard uses the signed-in user's real paper counts, recent papers, and processing states. It links to `/papers` for upload and text previews. Research saves single-paper conversations. Answer Quality Monitoring reports citation coverage, citation precision, answer completeness, and verification outcomes.

The workspace sidebar links to Dashboard, Library, and Research. Administrators also see Admin.

## Run locally

1. Copy `.env.example` to `.env` and add your Google web client ID.
2. Start the authentication API from `../backend`.
3. Start the frontend:

```bash
npm install
npm run dev
```

## Create a production build

```bash
npm run build
```
