"""Retrieval constants shared by the API and the offline retrieval benchmark.

Kept free of database and network dependencies so the isolated Retrieval CI environment
(requirements-retrieval-ci.txt) can import them.
"""

# Dense candidates retrieved before optional reranking.
RERANK_CANDIDATES = 15
