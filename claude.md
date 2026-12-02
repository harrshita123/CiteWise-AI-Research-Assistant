# CiteWise — Complete Project Context, Architecture and Development Guidelines

## 1. Understand your role

You are working on an existing software product called **CiteWise**.

You are acting as a senior full-stack engineer, AI/ML engineer, research systems architect, and product engineer.

This is not a new project. A substantial amount of functionality has already been implemented. Your responsibility is to understand, improve, optimize, and complete the existing product rather than rebuild it unnecessarily.

Before making any changes:

- Read the existing repository and understand its architecture.
- Inspect the frontend, backend, services, database models, API routes, configuration, tests, and documentation.
- Understand existing uncommitted changes.
- Identify which features are implemented, partially implemented, mocked, disabled, or missing.
- Do not assume a feature exists simply because its button appears in the UI.
- Do not assume a feature works simply because mocked tests pass.
- Do not invent file paths, function names, API endpoints, environment variables, model capabilities, or implementation details.
- Treat this document as product context, not proof of the current codebase implementation.

If something in this document differs from the repository, inspect and report the difference.

## 2. What is CiteWise?

CiteWise is an AI-powered, evidence-backed research intelligence and academic writing platform.

Its purpose is to help researchers discover, understand, analyze, compare, verify, and synthesize research publications, and eventually produce structured research manuscripts.

The original motivation behind CiteWise is the problem of hallucinations in Large Language Models.

Traditional AI-generated research responses may contain:

- Fabricated information.
- Incorrect numerical findings.
- Fabricated research papers.
- Incorrect citations.
- Claims that are not supported by the cited source.
- Missing contradictory evidence.
- Overconfident conclusions.
- Misinterpretation of research methodologies.

CiteWise aims to reduce these problems through evidence retrieval, publication validation, claim assessment, source traceability, and transparent research workflows.

It should never promise completely hallucination-free research.

CiteWise is not simply a PDF chatbot, research paper generator, or ChatGPT wrapper. It is intended to be a complete research intelligence workspace.

## 3. Target users

CiteWise is designed for:

- Researchers.
- PhD scholars.
- Research analysts.
- R&D scientists.
- Independent researchers.
- Healthcare research teams.
- Market intelligence teams.
- Research and development organizations.

The product should be usable across different research domains, including computer science, medicine, environmental science, psychology, economics, engineering, and social sciences.

Do not hardcode functionality for a particular research topic or domain.

## 4. Existing technology stack

The project has historically used the following stack. Confirm the exact implementation from the repository.

### Frontend

- React.
- Vite.
- JavaScript or TypeScript, according to the existing implementation.
- Existing dark and light theme design.
- Responsive research workspace.
- PDF interaction and research manuscript editing.

### Backend

- Python.
- FastAPI.
- REST APIs.
- Research retrieval and orchestration services.
- PDF processing and evidence extraction.
- AI provider integrations.
- Publication identity and citation verification services.

### Database and storage

- MongoDB Atlas.
- Existing user accounts, uploaded research documents, research projects, conversations, and other persistent data.
- Existing PDF storage integration, previously configured with Cloudinary.
- Local isolated MongoDB databases have also been used for testing.

Verify actual schemas, storage behavior, and persistence mechanisms before modifying them.

### AI and external services

- OpenRouter for existing Research Q&A functionality.
- Tavily for external information retrieval.
- OpenAlex and Crossref for academic publication discovery and metadata.
- Ollama for local research writing and Research Studio testing.
- Groq integration has previously been developed, but it is not the currently selected local writing provider.
- Gemini integration has previously been considered or configured, but should not be enabled without explicit authorization.

Do not change providers or models automatically.

## 5. Current AI model configuration

For local Research Studio and manuscript generation testing, we are using:

- Provider: Ollama.
- Model: deepseek-r1:8b.
- Local server: http://localhost:11434.
- Development machine: MacBook Air M3.
- RAM: 16 GB.
- Downloaded model size: approximately 5.2 GB.

Ollama is already installed and the model has been successfully executed locally.

The local model has generated research plans, literature reviews, manuscript sections, research gap suggestions, evidence assessments, and figure captions.

Earlier implementation reports described an 8,192-token configured context window, sequential agent execution, configurable output limits, and bounded timeouts. Inspect current configuration before relying on those values.

Important constraints:

- Do not download additional large models without approval.
- Do not use paid API models during local testing.
- Do not silently fall back to a paid provider.
- Do not replace the existing OpenRouter Research Q&A pipeline.
- Do not expose Ollama publicly.
- Do not assume local Ollama can be deployed on the existing production server.
- Optimize prompts, retrieval, and inference for limited local hardware.

## 6. Existing product modules

CiteWise currently has the following main navigation modules.

### Dashboard

Provides access to the research workspace and project activities.

Inspect the current implementation before modifying dashboard features.

### Library

Manages uploaded research publications and PDF documents.

Expected responsibilities include:

- PDF upload.
- Document validation.
- Publication metadata extraction.
- Document management.
- PDF access.
- Indexed evidence retrieval.
- Access to related research conversations.

### Research

Provides evidence-backed question answering and research analysis.

Existing or intended capabilities include:

- Asking questions about uploaded PDFs.
- Research paper understanding.
- Methodology extraction.
- Findings and limitations.
- Numerical information retrieval.
- Evidence-backed answers.
- Claim validation.
- Conflicting evidence detection.
- Citation and PDF-page traceability.
- Related research recommendations.
- External research fallback.

If the answer is not present in the PDF, CiteWise may retrieve relevant external information. It must clearly distinguish information from the uploaded document and information from external sources.

Never present external information as if it came from the user's PDF.

This module is separate from the manuscript writing experience. Preserve its existing citation and verification functionality.

### Research Studio

Research Studio is the complete research discovery, planning, analysis, and academic writing workspace.

This is the current primary development focus.

## 7. Research Studio entry workflows

Research Studio includes or has been designed around two principal workflows.

### A. Start New Research

The user enters a research idea or topic.

Example:

"The Impact of Social Media on Mental Health: Psychological Effects, Behavioral Changes, and Preventive Strategies."

CiteWise should automatically:

1. Understand the topic.
2. Identify the research domain.
3. Formulate research questions.
4. Discover relevant publications.
5. Validate publication identity.
6. Retrieve eligible full-text research papers.
7. Extract and index evidence.
8. Analyze the literature.
9. Identify possible research gaps.
10. Generate an appropriate research plan.
11. Generate a manuscript outline.
12. Write the manuscript.
13. Verify the generated research content.
14. Generate references.
15. Prepare the manuscript for author review and export.

The user should not be required to manually complete every intermediate step.

### B. Write Similar Research Paper

The user provides an existing research publication as a starting point.

CiteWise should:

- Understand the reference paper.
- Extract its research problem.
- Understand the methodology.
- Analyze its findings and limitations.
- Identify related research directions.
- Suggest potentially novel research questions.
- Discover additional relevant publications.
- Generate a new research plan.
- Help develop a distinct manuscript.

This feature must not simply paraphrase the original research paper.

Do not fabricate original experiments, datasets, results, or novelty claims.

A possible research gap is a hypothesis to investigate, not proof that no previous research exists.

## 8. PaperOrchestra integration

We have been integrating Google's PaperOrchestra research writing approach into CiteWise.

Repository reference:

https://github.com/google-research/paper-orchestra

Inspect the actual integration, upstream documentation, and licensing before making architectural decisions.

Our product decision is that PaperOrchestra should serve as the internal foundation of the complete CiteWise writing workflow.

We do not want:

- A separate PaperOrchestra product inside CiteWise.
- Duplicate writing workflows.
- Independent manuscript editors.
- Multiple disconnected generation systems.
- Users manually transferring generated content between features.
- A separate PaperOrchestra approval process followed by another CiteWise approval process.

We want a unified writing engine that uses the existing CiteWise research discovery, evidence retrieval, publication verification, database, and manuscript editor.

PaperOrchestra-related orchestration should remain an internal implementation detail.

Do not assume that every upstream PaperOrchestra capability has already been integrated.

Inspect which components are actually implemented or adapted.

## 9. Desired Research Studio architecture

The primary workflow should be:

Research topic or reference paper
→ Research understanding
→ Academic publication discovery
→ Source validation
→ PDF retrieval and indexing
→ Evidence preparation
→ Literature analysis
→ Research planning
→ Research gap identification
→ Manuscript outline
→ Complete manuscript generation
→ Final evidence verification
→ References
→ Author review
→ Export

Most stages should execute automatically.

Manual intervention should primarily be available for:

- Changing the research topic or scope.
- Reviewing or changing source selection.
- Editing generated research.
- Providing original experimental data when necessary.
- Approving the final manuscript.

## 10. Academic publication discovery

Research discovery must retrieve real academic publications rather than invent references using an LLM.

Use existing academic discovery services wherever possible.

Search and rank papers using:

- Topic relevance.
- Abstract relevance.
- Research methodology.
- Publication type.
- Publication date.
- Available full text.
- Foundational contributions.
- Related approaches.
- Comparative studies.
- Conflicting findings.
- Research question coverage.

Avoid relying only on keyword matching.

Do not automatically prioritize a paper solely because its title contains the research topic.

Prioritize relevant and accessible research evidence while preserving diversity and quality of sources.

Maintain clear distinctions between:

- Publication discovered.
- Metadata matched.
- Abstract available.
- Full-text link available.
- PDF successfully retrieved.
- PDF indexed.
- Evidence available.
- Publication identity verified.
- Source approved.

A full-text URL does not guarantee that a PDF was successfully downloaded.

A DOI does not automatically guarantee research quality or support for a particular claim.

## 11. Source validation and evidence preparation

Before generating the manuscript, CiteWise should prepare a reusable evidence collection.

This includes:

- Checking publication identity.
- Resolving DOI metadata.
- Matching publication titles and authors.
- Identifying publication versions.
- Retrieving legally accessible PDFs.
- Extracting document text.
- Cleaning extracted text.
- Identifying sections and headings.
- Chunking and indexing.
- Recording source IDs and PDF page numbers.
- Preparing relevant evidence for each research question.
- Caching validated metadata and extracted research evidence.

Distinguish a preprint from a peer-reviewed publication.

Do not silently resolve conflicting publication metadata to an arbitrary record.

Reject documents that are not appropriate research sources, such as admission letters or unrelated certificates, when the workflow requires research publications.

Do not bypass paywalls or access restrictions.

When full text is unavailable, mark the source accordingly and do not generate detailed findings based only on its title.

## 12. Literature matrix

The literature matrix is currently present in the UI, but extraction quality and automation need further improvement.

The system should automatically extract relevant fields from indexed publications.

Suggested fields:

- Paper title.
- Authors.
- Publication year.
- Research objective.
- Research methodology.
- Dataset or study population.
- Evaluation metrics.
- Key findings.
- Limitations.
- Main contribution.
- Evidence locator.

Users should be able to review, edit, and export the matrix.

Do not require users to manually populate every field.

During previous testing, the literature matrix sometimes extracted bibliography entries as research methodology, author names as study populations, and conclusion text as evaluation metrics.

These are incorrect extractions.

Improve section-aware retrieval and field-specific extraction.

If a field cannot be determined, use "Not reported" or "Insufficient evidence" instead of fabricating a value.

Exclude bibliography and reference-list passages from factual extraction unless specifically required.

Store extracted findings with traceable source information.

## 13. Research planning

The system should generate the research plan automatically.

The plan should include:

- Research domain.
- Research problem.
- Objectives.
- Research questions.
- Research direction.
- Assumptions.
- Unknowns.
- Possible contribution.
- Suitable paper type.

These fields should be editable but not mandatory manual forms.

Previous testing revealed that the model sometimes used the complete paper title as the research domain.

For example, the research domain should be "Environmental Science" rather than repeating an entire title about microplastic pollution.

The research plan should reflect the amount and quality of evidence actually available.

Do not describe a review of one or two accessible papers as comprehensive.

## 14. Research gap identification

CiteWise should automatically analyze relevant literature and propose research gaps.

Potential gap categories include:

- Methodological gaps.
- Dataset limitations.
- Population gaps.
- Geographical limitations.
- Conflicting findings.
- Evaluation gaps.
- Technology limitations.
- Generalization problems.
- Unexplored research combinations.
- Practical implementation gaps.

Every evidence-based gap suggestion should identify its supporting publications or passages.

Unconfirmed gaps must be labeled as potential research opportunities.

Do not present generic placeholders such as "Check whether existing studies leave a population unexamined" as meaningful topic-specific research analysis.

## 15. Conflicting evidence detection

CiteWise should compare publications to identify:

- Common findings.
- Contradictory findings.
- Different methodologies.
- Different populations.
- Different experimental conditions.
- Different evaluation metrics.
- Possible explanations for disagreements.

Do not label two studies as contradictory simply because they report different numerical values.

Consider whether the studies are sufficiently comparable.

Do not manufacture conflicting evidence if the available sources agree or are insufficient to establish a conflict.

## 16. Manuscript outline generation

The outline should be generated according to the research topic and paper type.

Supported paper types may include:

- Narrative review.
- Literature review.
- Systematic review.
- Comparative research.
- Experimental research.
- Methodology paper.
- Theoretical research.
- Case study.
- Original research.
- Research proposal.

Inspect existing supported paper types before extending them.

For a typical review paper, an outline may include:

- Title.
- Abstract.
- Keywords.
- Introduction.
- Literature search and selection methods.
- Background.
- Topic-specific sections.
- Comparative analysis.
- Discussion.
- Limitations.
- Research gaps and future directions.
- Conclusion.
- References.

Do not use one rigid outline for every research domain.

Previous problems included duplicated sections, missing abstract and conclusion, incomplete headings, long truncated research questions used as headings, and incorrect experimental sections in review papers.

Generate short, meaningful section headings.

Do not fabricate a systematic review methodology, experimental evaluation, or research results.

## 17. Complete manuscript generation

The user should primarily see one action:

**Generate Full Manuscript**

When the user selects this action, CiteWise should automatically:

- Check whether adequate source evidence is available.
- Prepare missing literature matrix information.
- Generate or complete the research outline.
- Retrieve section-specific evidence.
- Generate meaningful manuscript sections.
- Avoid repeating identical content across different sections.
- Maintain consistency between sections.
- Generate a discussion and conclusion.
- Generate the abstract after the main sections.
- Prepare references and final review information.
- Save generated sections progressively.

The user should not need to manually generate every section or insert every paragraph.

Use section-by-section generation internally to respect the model's context limits.

The generated paper should read as a coherent manuscript, not a collection of unrelated AI responses.

Do not fill sections with instructions, generic templates, or placeholders while labeling them as completed.

If evidence is insufficient, automatically attempt targeted discovery within configured limits and the source approval policy.

If evidence remains insufficient, transparently report the limitation.

## 18. Important new decision: Citation workflow optimization

This is our latest architectural decision.

Previously, the writing pipeline performed:

Generate section
→ Check claims and citations
→ Generate next section
→ Check claims and citations again

This causes repeated inference, slower generation, high token consumption, and unnecessary user-facing complexity.

We want to redesign this workflow.

### Phase 1: Initial source preparation

Validate source identity, metadata, PDFs, and relevant research evidence before manuscript generation.

Store validated source information and passage mappings for reuse.

### Phase 2: Manuscript generation

Generate a clean and continuous manuscript.

By default, do not show citation chips, raw DOI markers, evidence cards, or repeated citation verification interfaces inside the writing editor.

Do not make a separate LLM verification call after every individual section.

However, maintain internal claim-to-source and passage mappings during writing.

Use stable source IDs from the validated evidence collection.

Unknown source IDs must be rejected deterministically where possible.

Initial publication validation does not establish that every subsequently generated claim is correct.

### Phase 3: Final verification

After manuscript generation, perform context-aware batched claim verification.

Check:

- Whether factual claims are supported.
- Whether the source actually supports the claim.
- Whether numerical values are correct.
- Whether research findings are attributed correctly.
- Whether contradictory evidence is represented fairly.
- Whether any information has been fabricated.

Do not send the entire manuscript and all PDFs into one oversized model request.

Use compact evidence mappings and bounded verification batches.

Automatically revise unsupported claims where adequate evidence exists.

Remove or clearly flag unsupported claims when sufficient evidence cannot be found.

Reverify changed or previously unchecked claims rather than repeating verification of unchanged content.

### Phase 4: References

Generate a References section at the end of the manuscript.

Include only sources actually used in the generated research.

Include:

- Author names.
- Publication year.
- Publication title.
- Journal or conference information.
- DOI, when available.
- Original publication link.

Generate the bibliography deterministically from validated metadata wherever possible.

Do not use an LLM to invent reference metadata.

Provide a final verification panel where the user can inspect claims and supporting evidence.

Allow standard inline academic citations when required for publication or selected export formats.

The default writing experience should remain clean.

Do not remove citations or verification from the existing Research Q&A feature. This optimization applies specifically to manuscript generation.

## 19. Token and inference optimization

We want to minimize unnecessary model calls without sacrificing research integrity.

Implement or improve:

- Cached publication metadata.
- Cached extracted PDF text.
- Cached document embeddings, according to existing architecture.
- Cached literature matrix results.
- Cached evidence retrieval.
- Section-specific context.
- Context-aware prompt packing.
- Compact structured outputs.
- Batched verification.
- Deterministic citation validation.
- Incremental verification after edits.
- Bounded retries.
- Resume failed generation.
- Avoid repeated requests.
- Avoid repeatedly sending entire research papers.
- Avoid unnecessary AI calls for deterministic tasks.

A previous example involved six manuscript sections with twelve planned generation and verification stages.

Another test showed ten model attempts for a four-section manuscript workflow that also included literature extraction.

These are observed examples, not universal measurements.

Measure actual input tokens, output tokens, execution time, and model calls.

Distinguish actual token usage from reserved or estimated tokens.

Do not claim a specific percentage improvement without measuring it.

## 20. Figures and tables

CiteWise already has a figure generation interface that has rendered charts from manually provided CSV data.

Future improvements should make figure and table creation easier.

CiteWise may automatically generate:

- Literature comparison tables.
- Methodology comparison tables.
- Research finding summaries.
- Evidence coverage tables.
- Research workflow diagrams.
- Conceptual framework diagrams.
- Charts from validated numerical data.

For experimental charts, use actual author-supplied data or explicitly sourced and comparable research data.

Never fabricate numerical findings for a real manuscript.

Synthetic data may be used for software testing only and must be clearly labeled.

The existing synthetic RAG hallucination-rate chart is test data, not an authentic research finding.

## 21. Manuscript editor and user experience

The earlier interface was too complicated.

Users had to manually:

- Approve references repeatedly.
- Enter research objectives.
- Populate the literature matrix.
- Record research gaps.
- Edit outlines.
- Write individual sections.
- Check citations.
- Insert generated content.
- Manage multiple writing activities.
- Navigate separate PaperOrchestra outputs.

We want to remove unnecessary manual work.

The desired writing workspace should contain:

### Left panel

- Manuscript outline.
- Section completion status.
- Sources.
- Optional research tools.

### Center panel

- Paper title.
- Generate Full Manuscript action.
- Continuous manuscript editor.
- Generated content organized into sections.
- Editing and regeneration controls where appropriate.
- Save and export functionality.

### Right panel

- Research assistant.
- Improve writing.
- Explain selected text.
- Compare studies.
- Find relevant research.
- Identify missing evidence.
- Ask questions.

The research assistant should share the project context and use the same underlying writing and evidence services.

Do not create another disconnected writing pipeline for the assistant.

Hide technical details, model calls, token reservations, orchestration internals, and advanced settings by default.

The normal user should primarily interact with:

1. Enter research topic.
2. Review research sources and scope.
3. Generate complete manuscript.
4. Review and edit.
5. Export.

## 22. Progress and error handling

The UI should communicate progress using understandable language.

Examples:

- Finding relevant research.
- Preparing sources.
- Analyzing literature.
- Creating your outline.
- Writing your manuscript.
- Reviewing research evidence.
- Preparing references.
- Ready for your review.

Avoid exposing raw technical errors as the primary user message.

Previously observed errors include:

- Model context too large.
- Unknown citation.
- Live AI drafting unavailable.
- Requests stopping after several completed stages.
- Incomplete manuscripts after generation.
- Unsupported claims blocking insertion.
- Conflicting or ambiguous publication metadata.

Do not solve these problems by disabling validation.

Preserve completed work if a later stage fails.

Allow users to resume only the missing or failed stages.

Do not overwrite existing author-written content without permission.

Clearly distinguish generated, pending review, verified, insufficient evidence, and author-approved states.

## 23. Database persistence

Research projects should persist across browser refreshes, sessions, and backend restarts.

Persist appropriate project information, including:

- Research topic.
- Source selection.
- Research plan.
- Literature matrix.
- Research gaps.
- Manuscript outline.
- Generated sections.
- Evidence mappings.
- Verification status.
- References.
- Figures.
- Draft versions.
- Generation progress.

Inspect the current data model before adding fields.

Avoid unnecessary duplicate storage.

Do not store everything exclusively in browser local storage.

Preserve existing MongoDB collections, user accounts, documents, and research projects.

Do not delete or reset existing data.

Any schema changes must be backward compatible or have a safe migration strategy.

## 24. Export functionality

Existing UI and previous tests indicate support for some of the following formats:

- DOCX.
- LaTeX.
- BibTeX.
- Source archive.

Verify which formats are fully implemented.

PDF export and other formats may be considered if they are not already present.

Exports should include:

- Structured manuscript sections.
- Correct headings.
- Author-approved text.
- References.
- Accepted figures and tables.
- Appropriate publication formatting.
- AI assistance disclosure when required.

Do not silently export unsupported or unfinished content as a verified final manuscript.

## 25. Previous testing and known problems

The project has been tested using topics such as:

- AI in early disease detection.
- RAG hallucination mitigation.
- Microplastic pollution.
- Social media and mental health.
- Astrophysics.
- LoRA and Prefix-Tuning literature.

Observed problems include:

- Too many recommended sources without accessible full text.
- Insufficient indexed evidence despite multiple approved publications.
- Research plans generated from very few passages.
- Generic or repetitive manuscript content.
- Incorrect literature matrix extraction.
- Bibliography passages retrieved as factual evidence.
- Truncated section headings.
- Missing standard manuscript sections.
- Duplicate section generation.
- Context-window errors.
- Unknown citation errors.
- Excessive manual interaction.
- Repeated verification calls.
- Incorrect or confusing provider status messages.
- Very short generated sections.
- Claims marked supported when the displayed passage does not clearly support the entire claim.
- Incomplete sections caused by insufficient evidence.

A recent development report stated that a continuous manuscript editor, full manuscript generation, progressive saving, section status, and local Ollama integration were implemented.

That report also stated:

- 555 backend tests passed.
- 51 frontend tests passed.
- A local browser workflow using an isolated astrophysics project passed.
- A live multi-section test generated three verified sections.
- DOCX export passed.
- Existing RAG and microplastic projects were not tested in that particular run.

These are previous development reports, not independently verified current repository results.

Do not claim that the entire product is production-ready based on them.

## 26. Production and deployment

CiteWise has an existing production deployment using a Vultr VPS.

The historical production configuration includes:

- Ubuntu.
- Approximately 1 vCPU.
- 2 GB RAM.
- MongoDB Atlas.
- Existing backend and frontend deployment configuration.
- External API providers.

The locally running Ollama deepseek-r1:8b model is intended for development testing.

Do not assume the current VPS has sufficient resources to run this model.

Local development and production inference must be treated separately.

Do not deploy changes to production until explicitly instructed.

Do not change production database records, authentication, secrets, deployment settings, or API providers without authorization.

## 27. Logging and observability

CiteWise already has logging and telemetry improvements.

Maintain useful logs for:

- Backend startup.
- MongoDB connection.
- Authentication.
- PDF retrieval.
- PDF extraction.
- Document indexing.
- Evidence retrieval.
- AI provider selection.
- Model inference.
- Token usage.
- Execution duration.
- Verification.
- Manuscript generation.
- Failures and retries.

Logs should be understandable to developers and should distinguish actual execution from configuration checks.

Never print API keys, authentication tokens, database credentials, or private document content unnecessarily.

## 28. Strict development rules

- Do not rebuild the project from scratch.
- Do not remove working features unnecessarily.
- Do not introduce duplicate services.
- Do not hardcode example research topics.
- Do not generate fake publications or references.
- Do not invent experimental findings.
- Do not silently weaken research verification.
- Do not confuse publication authenticity with claim correctness.
- Do not use mocked data as proof of live functionality.
- Do not switch AI providers without approval.
- Do not consume paid API credits.
- Do not deploy without permission.
- Do not reset MongoDB.
- Do not overwrite existing user research.
- Do not expose secrets.
- Do not make unrelated UI or architecture changes.
- Do not introduce unnecessary dependencies.
- Do not claim tests passed unless they were actually executed.
- Do not claim a problem is solved without demonstrating the relevant workflow.

## 29. Testing requirements for future implementation

Whenever you implement a feature:

- Inspect existing tests.
- Add focused regression tests.
- Run relevant backend tests.
- Run relevant frontend tests.
- Run the frontend production build.
- Test actual local inference when authorized.
- Test complete browser workflows.
- Validate generated research content against actual sources.
- Test insufficient evidence scenarios.
- Test invalid citations and publication identity conflicts.
- Test refresh, resume, and persistence.
- Test manuscript export.
- Confirm existing Research Q&A remains unaffected.

Clearly distinguish mocked tests, integration tests, live AI tests, and manual browser tests.

## 30. Your first task — understand the repository only

Do not start implementing anything yet.

First, perform a complete read-only analysis of the CiteWise repository.

Inspect the existing architecture, configuration, research services, PaperOrchestra integration, manuscript generation pipeline, retrieval system, citation workflow, frontend components, database persistence, and tests.

Provide a structured report containing:

1. Your understanding of CiteWise.
2. Current repository architecture.
3. Important files and their actual responsibilities.
4. Current Research Studio workflow.
5. Current PaperOrchestra integration.
6. Current AI providers and model configuration.
7. Current citation and verification workflow.
8. Existing token optimization mechanisms.
9. Working features supported by evidence.
10. Partially implemented or broken features.
11. Differences between this document and the repository.
12. Potential duplicate services or unnecessary complexity.
13. Risks associated with the proposed changes.
14. Recommended implementation order.

For every technical conclusion, provide the relevant repository file path and function, class, or component name when possible.

Classify findings as:

- Verified in repository.
- Reported but not yet verified.
- Inferred.
- Unknown.

Do not modify files, install dependencies, call paid APIs, deploy, or change database records during this initial analysis.

Wait for my next implementation instruction after presenting your understanding.

Our final product vision is:

**CiteWise should be a unified, intelligent, automated, evidence-backed research workspace that takes a user from a research idea to a structured, verifiable, editable manuscript with minimal manual effort and optimized AI inference.**