# CiteWise system design

[Return to the project README](../README.md)

## Goals and operating constraints

CiteWise takes a research question from an uploaded paper to an answer with traceable evidence. It also lets authors build and export a manuscript from approved sources. The design keeps research records private to each account, retains completed work as a manuscript grows, and uses a single inference slot on a connected Ollama device.

| Requirement | Design decision |
| --- | --- |
| A citation can be checked in its original context | Store page locations with PDF chunks. Resolve generated source IDs to retrieved passages and verify quotes against the text. |
| Research data is private to the account that owns it | Authenticate API requests and include the owner in record lookup, retrieval, conversation access, and job operations. |
| A manuscript survives interruptions | Keep project versions and job checkpoints in MongoDB. Persist completed steps and resume at an unfinished one. |
| Inference demand stays within device capacity | Share a bounded admission queue and rolling request limits across Research and Studio. |
| Saved work remains useful without inference | Read persisted conversations and projects independently of the model. Reuse verified PDF answers when the cache key still matches. |

## Component boundaries

Caddy serves the React build and forwards API traffic to FastAPI. FastAPI is the authorization boundary and coordinates retrieval, verification, writing, and export. MongoDB holds the workspace state. Cloudinary holds original PDFs, while ChromaDB holds the searchable passage index on persistent storage. The Ollama device receives selected text for inference over a loopback-bound SSH tunnel. Academic registries provide publication metadata. Tavily receives the submitted question when external retrieval is enabled for that question.

## Main request paths

1. **Upload a paper.** The API validates the upload and checks for duplicates within the account. PyMuPDF extracts page text, MiniLM embeds the chunks, and ChromaDB indexes them under the owner and paper. The application keeps PDF and publication metadata so a passage can link back to its original page.
2. **Ask a question.** After checking session and paper ownership, the API looks for an eligible verified answer. On a miss, it retrieves relevant passages and either extracts a supported fact or uses Qwen to draft from the passages. Verification checks citations, quotes, quantities, and attribution. A question without enough support can return a partial answer or abstention. If external retrieval is enabled, any external findings are attributed separately.
3. **Write a manuscript.** A Studio request creates a project-scoped job against a saved version. The worker reads approved sources, runs the required drafting or review stages, and saves checkpoints as work advances. DeepSeek handles model-assisted writing and refinement. Final export checks the manuscript and references, then produces the requested document format.

## Failure handling and design trade-offs

| Condition | Behavior |
| --- | --- |
| Inference slot is busy | Requests can wait in the bounded queue. At capacity or after a wait timeout, the caller receives a retry response. Studio tracks manuscript jobs separately. |
| Ollama or its tunnel disconnects | Model-assisted work can pause or fail with a retry path. The user can still open saved research, and completed Studio sections remain available. |
| Verification is incomplete | CiteWise can show the supporting passages and identifies gaps. In Studio, draft and final exports apply different checks. |
| A paper is re-indexed or changes | The verified-answer cache keys include the paper version, which prevents silent reuse of a result for the old index. |
| A project changes during writing | Version checks protect concurrent edits. Checkpoints preserve completed work and let authors resume from the current state. |

Keeping the vector index separate from MongoDB allows passage search and workspace reads to use different access patterns. The deployment must preserve both stores. The Ollama concurrency controls are in-process and shared by the two adapters, which is why production runs one API worker. Expanding to multiple API workers would require shared admission coordination across processes.

## System overview

```mermaid
flowchart TB
    U["Researcher"] --> W["React + TypeScript browser"]
    W --> C["Caddy · HTTPS"]
    subgraph V["Vultr application host"]
      C --> F["Vite static build"]
      C --> A["FastAPI · authentication and owner checks"]
      A --> P["PyMuPDF · PDF ingestion"]
      P --> E["MiniLM embeddings"]
      E --> I["ChromaDB · persistent vector index"]
      A --> R["Research Q&A · retrieval and claim verification"]
      R --> I
      A --> S["Research Studio · PaperOrchestra and exports"]
      R --> G["Provider adapters · shared admission"]
      S --> G
    end
    A --> M["MongoDB Atlas · workspace records"]
    P --> D["Cloudinary · private original PDFs"]
    A --> B["Academic discovery and publication registries"]
    R --> T["Tavily · opt-in external retrieval"]
    G --> O["Ollama · private device via SSH"]
    O --> Q["Qwen3 4B Instruct"]
    O --> DS["DeepSeek R1 8B"]
```

## Retrieval and verification

```mermaid
flowchart TB
    U["Upload"] --> V["Validate file and ownership"] --> P["Extract page text"] --> C["Chunk with page locations"]
    C --> E["Embed locally"] --> I["Index per owner and paper"]
    Q["Question + relevant thread context"] --> R["Retrieve and rank passages"]
    I --> R
    R --> X{"Can the evidence answer?"}
    X -->|Exact extract supported| M["Map citations to pages"]
    X -->|Synthesis needed| G["Generate from identified passages"]
    G --> K["Verify claims and quotes"] --> M
    X -->|Evidence gap| A["Abstain or try opted-in external search"]
    A --> K
    M --> S["Respond and save eligible results"]
```

## Research Q&A sequence

```mermaid
sequenceDiagram
    actor U as Researcher
    participant B as React frontend
    participant A as FastAPI
    participant I as Session and ownership checks
    participant C as Verified-answer cache
    participant R as Retrieval service
    participant L as Ollama model
    participant T as Tavily
    participant V as Claim verifier
    participant P as Citation mapping
    participant D as MongoDB
    U->>B: Ask about a selected PDF
    B->>A: POST research/ask
    A->>I: Validate session and paper ownership
    I->>D: Read session and paper metadata
    alt Signed out or resource unavailable
        A-->>B: Authentication or resource error
    else Owned, indexed paper
        A->>C: Look up scoped, versioned answer
        alt Eligible cache hit
            C-->>A: Verified answer and saved citations
        else Fresh question
            A->>R: Retrieve relevant owned passages
            R-->>A: Page-mapped evidence
            alt Exact answer supported
                A->>P: Map source and page
            else PDF synthesis possible
                A->>L: Generate using selected excerpts
                L-->>A: Structured answer with source IDs
                A->>V: Validate quotes, quantities, and claim support
                V->>P: Resolve cited spans and pages
            else PDF evidence insufficient
                opt User allowed external search
                    A->>T: Search the entered question
                    T-->>A: External evidence candidates
                    A->>L: Synthesize external evidence separately
                    A->>V: Verify claims against external passages
                    V->>P: Resolve external citations
                end
                A->>A: Retain supported material or abstain
            end
            opt Verified PDF-only result
                A->>C: Store reusable result
            end
        end
        A->>D: Save result in owned conversation when eligible
        A-->>B: Answer, support status, and sources
        B-->>U: Display answer and clickable evidence
    end
```

An external result has its own provenance and does not change what the PDF establishes. The research endpoints authorize the selected paper and conversation before retrieval or inference. Saved thread reads, eligible cache hits, and direct extraction avoid repeated generation.

## Multi-paper research

```mermaid
flowchart LR
    Q["Comparison question"] --> A["Validate 2–4 owned papers"]
    A --> R["Retrieve independently per study"]
    R --> P1["Paper A passages and page IDs"]
    R --> P2["Paper B passages and page IDs"]
    R --> P3["Optional additional studies"]
    P1 --> G["Draft study-attributed claims"]
    P2 --> G
    P3 --> G
    G --> V["Check claim scope, quotations, and study association"]
    V --> S["Supported comparison and cited passages"]
    V --> N["Identify missing evidence or abstain"]
```

Retrieval allocates evidence per study. Study labels guide attribution while the original passage is used as proof. The verifier can reject unsupported pooling, comparisons with mismatched units, or claims assigned to the wrong study. Missing evidence is listed by study when appropriate.

## PaperOrchestra writing

```mermaid
flowchart TB
    U["Author and project plan"] --> P["Approved sources, indexed passages, project version"]
    P --> J["Persistent job and stage coordinator"]
    J --> O["Outline and section plan"]
    J --> L["Literature synthesis"]
    J --> W["Section-writing role"]
    J --> A["Assistant and refinement role"]
    J --> F["Figure and diagram service"]
    O --> C["Versioned project and job checkpoints"]
    L --> C
    W --> V["Evidence and citation verification"]
    A --> V
    F --> C
    V --> C
    C --> J
    C --> R["Author review and evidence corrections"]
    R --> X["Export with references and approved figures"]
```

PaperOrchestra integrates specialized roles into a shared job runner. The outline defines section intent and order. Literature and writing roles use bounded evidence. Refinement works on selected sections and preserves checked claims where supported. The figure service builds source-selection and author-specified visuals with a review step. The application can derive record-backed sections without sending them to a model.

The worker leases runs, records the project version and stage cursor, and saves completed work before advancing. A retry can reuse durable work and rerun the unfinished stage. An author can inspect or replace a proposed artifact under the project's current version. See the [integration documentation](../backend/PAPER_ORCHESTRA.md) and [upstream attribution](../backend/app/vendor/paper_orchestra/NOTICE).

## Studio journey

```mermaid
flowchart LR
    N["Start New Research · topic"] --> U["Understand · scope, question, plan"]
    B["Build on Existing Research · reference structure"] --> U
    U --> R["Research · discover, review, approve"]
    R --> E["Acquire permitted full text and index evidence"]
    E --> W["Write · outline, draft, refine"]
    W --> O["Originality Check · deterministic matching"]
    O -->|Revision required, attempts left| L["Return to literature review"]
    L --> W
    O -->|No unresolved issues or human review| F["Format · IEEE Conference or Springer LNCS"]
    F --> C["Review · claims, similarity, references, formatting"]
    C -->|More evidence needed| R
    C -->|Ready| X["Export manuscript and source files"]
```

The originality review, the bounded revision loop and the publication template engine are described in
[originality-and-formatting.md](originality-and-formatting.md).

## Production deployment

```mermaid
flowchart LR
    A["Authenticated browser"] -->|HTTPS| C["Caddy"]
    subgraph V["Vultr"]
      C --> F["React static assets"]
      C --> U["FastAPI + Uvicorn · systemd"]
      U --> L["Persistent disk · Chroma and embedding models"]
      U --> Q["Shared inference admission · loopback"]
    end
    U --> M["MongoDB Atlas"]
    U --> P["Cloudinary PDF storage"]
    U --> T["Tavily and academic registries"]
    Q -->|Loopback-bound reverse SSH tunnel| O["Private Ollama runtime"]
    O --> R["Independent Research model"]
    O --> S["Independent Studio model"]
```

Production uses one application worker so the same in-process admission control covers both inference lanes. Model availability depends on the connected device. A bounded wait and retry path handle congestion; persisted Studio checkpoints protect completed stages during a disconnect. The Vercel demonstration is separate and uses prepared data.

## Data relationships

```mermaid
erDiagram
    USERS ||--o{ AUTH_SESSIONS : has
    USERS ||--o{ PAPERS : owns
    USERS ||--o{ CONVERSATIONS : owns
    USERS ||--o{ STUDIO_PROJECTS : owns
    PAPERS ||--o{ CONVERSATIONS : anchors
    PAPERS ||--o{ PASSAGE_INDEX : indexes
    CONVERSATIONS ||--o{ EMBEDDED_MESSAGES : contains
    EMBEDDED_MESSAGES ||--o{ EMBEDDED_EVIDENCE : cites
    STUDIO_PROJECTS ||--o{ EMBEDDED_SECTIONS : contains
    STUDIO_PROJECTS ||--o{ EMBEDDED_REFERENCES : approves
    EMBEDDED_SECTIONS ||--o{ EMBEDDED_REVISIONS : retains
    STUDIO_PROJECTS ||--o{ ORCHESTRA_RUNS : schedules
    PAPERS ||--o{ RESEARCH_ANSWER_CACHE : scopes
    ORCHESTRA_RUNS ||--o{ EMBEDDED_ARTIFACTS : checkpoints
    STUDIO_PROJECTS }o..o{ STUDIO_WRITING_CACHE : reuses
    USERS {
        string _id
    }
    CONVERSATIONS {
        string _id
        string owner_id
        string paper_id
        array messages
    }
    STUDIO_PROJECTS {
        string _id
        string owner_id
        object project
        int version
    }
    ORCHESTRA_RUNS {
        string _id
        string owner
        string project
        int cursor
        string status
        array artifacts
    }
```

This is a logical document map. The uppercase names represent actual lowercase collection names except `PASSAGE_INDEX`, which is ChromaDB, and names starting with `EMBEDDED_`, which are nested data.

| Record | Implementation |
| --- | --- |
| `users`, `auth_sessions`, and `papers` | Accounts, revocable sessions, and PDF metadata or storage references. PDFs and vectors are stored outside the user document. |
| `conversations.messages[]` | Messages with source references, claim and verification details, and optional feedback. |
| `research_answer_cache` | Eligible verified answers keyed by owner, paper version, question, and provider configuration. |
| `studio_projects.project` | Versioned project content, including sections, source references, and section history. |
| `orchestra_runs` | Job state, stage cursor, reservations, and generated artifacts. |
| `studio_writing_cache`, `studio_discovery_cache`, `discovery_records` | Reusable stage results and bibliographic metadata or lookup results. |
| `llm_request_budget`, configuration-dependent provider ledgers, and in-process Ollama admission | Request and usage controls. Ollama's per-owner and shared rolling inference limits live in the running application process. |

The [repositories](../backend/app/repositories), [application initialization](../backend/app/main.py), and [Studio data model](../frontend/src/studio/model.ts) are the source of truth for persisted shapes.
