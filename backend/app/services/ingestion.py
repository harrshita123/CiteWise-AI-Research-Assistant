from functools import cached_property
from hashlib import sha256
from pathlib import Path

from ..config import Settings
from ..providers.embeddings import LocalEmbeddings
from ..paper_models import ChunkResponse
from ..repositories.vectors import VectorRepository
from ..telemetry import stage
from .pdf_processing import PageText, create_chunks, extract_pages
from .pdf_storage import CloudinaryPdfStorage, LocalPdfStorage


class IngestionService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.embeddings = LocalEmbeddings(settings.data_directory / "models")

    @cached_property
    def vectors(self) -> VectorRepository:
        return VectorRepository(self.settings.data_directory / "chroma")

    @cached_property
    def local_storage(self) -> LocalPdfStorage:
        return LocalPdfStorage(self.settings.data_directory / "uploads")

    @cached_property
    def cloudinary_storage(self) -> CloudinaryPdfStorage:
        return CloudinaryPdfStorage(self.settings)

    def storage_for(self, provider: str):
        if provider == "local":
            return self.local_storage
        if provider == "cloudinary":
            return self.cloudinary_storage
        raise ValueError("Unknown PDF storage provider.")

    def file_path(self, paper_id: str) -> Path:
        # Existing local papers still use their server-generated file path.
        return self.local_storage.path(paper_id)

    def read_original(self, paper: dict) -> bytes:
        limit = self.settings.max_pdf_size_mb * 1024 * 1024
        storage = self.storage_for(paper.get("storage_provider", "local"))
        content = storage.read(paper["_id"], limit)
        if len(content) > limit or sha256(content).hexdigest() != paper["file_hash"]:
            raise ValueError("Stored PDF does not match the uploaded document.")
        return content

    def recommendation_pages(self, paper: dict) -> list[ChunkResponse]:
        """Read page-anchored evidence when the searchable index is absent."""
        with stage("pdf_extraction", origin="original_pdf") as metrics:
            _, pages = extract_pages(self.read_original(paper), self.settings.max_pdf_pages,
                                     self.settings.max_pdf_characters)
            metrics["page_count"] = len(pages)
        size = min(32, len(pages))
        positions = {round(i * (len(pages) - 1) / max(1, size - 1)) for i in range(size)}
        return [ChunkResponse(chunk_index=-page.page_number, page_number=page.page_number,
                              text=page.text, content_hash=sha256(page.text.encode()).hexdigest())
                for index, page in enumerate(pages) if index in positions]

    def process(self, owner_id: str, paper_id: str, content: bytes,
                prepared: tuple[int, list[PageText]] | None = None) -> dict[str, int]:
        with stage("pdf_processing") as timing:
            if prepared is None:
                with stage("pdf_extraction", announce=True) as extraction:
                    prepared = extract_pages(content, self.settings.max_pdf_pages, self.settings.max_pdf_characters)
                    extraction["page_count"] = prepared[0]
            page_count, pages = prepared
            with stage("pdf_chunking") as chunking:
                chunks = create_chunks(pages, self.embeddings.tokenizer())
                chunking["chunk_count"] = len(chunks)

            with stage("pdf_indexing", chunk_count=len(chunks), announce=True):
                batch_size = self.settings.embedding_batch_size
                for start in range(0, len(chunks), batch_size):
                    batch = chunks[start:start + batch_size]
                    embeddings = self.embeddings.embed([chunk.text for chunk in batch])
                    self.vectors.save(owner_id, paper_id, batch, embeddings)

            storage = self.local_storage if self.settings.citewise_demo_mode else self.cloudinary_storage
            with stage("pdf_storage", backend="local" if self.settings.citewise_demo_mode else "cloudinary"):
                storage.save(paper_id, content)
            counts = {"page_count": page_count, "chunk_count": len(chunks)}
            timing.update(counts)
            return counts

    def index_sections(self, owner_id: str, paper_id: str, chunks) -> dict[str, int]:
        """Index pre-extracted non-PDF evidence (e.g. JATS sections) into the vector store.

        Reuses the same embedding + Chroma save as PDFs; the locator rides in each
        chunk's `section` with page_number=0. No PDF storage is written.
        """
        with stage("evidence_indexing", chunk_count=len(chunks), announce=True):
            batch_size = self.settings.embedding_batch_size
            for start in range(0, len(chunks), batch_size):
                batch = chunks[start:start + batch_size]
                embeddings = self.embeddings.embed([chunk.text for chunk in batch])
                self.vectors.save(owner_id, paper_id, batch, embeddings)
        return {"chunk_count": len(chunks)}

    def cleanup(self, owner_id: str, paper_id: str, provider: str = "local") -> None:
        self.vectors.remove(owner_id, paper_id)
        self.storage_for(provider).delete(paper_id)

    def preview(self, owner_id: str, paper_id: str, offset: int = 0, limit: int = 10) -> list[ChunkResponse]:
        return self.vectors.preview(owner_id, paper_id, offset, limit)
