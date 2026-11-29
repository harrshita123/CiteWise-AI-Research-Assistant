import unittest

from app.services.demo_research import SAMPLE_PDF

# The CC-BY sample article is not committed; fetch it with scripts/fetch_fixtures.py.
requires_sample_pdf = unittest.skipUnless(
    SAMPLE_PDF.exists(), "sample PDF fixture absent; run `python -m scripts.fetch_fixtures` from backend/")
