#!/bin/sh
set -eu
cd "$(dirname "$0")/../backend"
export MONGODB_URI=mongodb://127.0.0.1:29731 MONGODB_DATABASE=citewise_product_audit_fixture
export JWT_SECRET=product-audit-fixture-signing-value-000000 GOOGLE_CLIENT_ID=fixture
export CLOUDINARY_CLOUD_NAME=fixture CLOUDINARY_API_KEY=fixture CLOUDINARY_API_SECRET=fixture
export ALLOWED_ORIGINS=https://audit.example SESSION_COOKIE_SECURE=true
export CITEWISE_DEMO_MODE=false STUDIO_OLLAMA_ENABLED=false STUDIO_GROQ_ENABLED=false STUDIO_GEMINI_ENABLED=false
export OPENROUTER_API_KEY='' TAVILY_API_KEY=''
export PYTHONPATH=.:tests:../audit
python_bin="${AUDIT_PYTHON:-python3}"
"$python_bin" -m unittest -v test_auth test_auth_throttle
SESSION_COOKIE_SECURE=false "$python_bin" -m unittest -v test_papers.PdfProcessingTests \
  test_papers.PaperApiTests test_papers.PaperRepositoryTests test_dependencies test_research \
  test_openrouter_answers test_answer_quality test_claim_verification test_evidence_acquisition \
  test_paper_discovery test_telemetry test_manuscript_visuals test_export_references test_orchestra.EndpointTests \
  test_orchestra.AgentTests test_studio_journey.LocalJourneySessionTests test_studio_journey.LocalEvidenceRecoveryTests
(
  unset CLOUDINARY_CLOUD_NAME CLOUDINARY_API_KEY CLOUDINARY_API_SECRET
  "$python_bin" -m unittest -v test_papers.StorageSettingsTests
)
