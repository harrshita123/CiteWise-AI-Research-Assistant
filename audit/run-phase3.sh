#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

python_bin=${AUDIT_PYTHON:-python3}
fixture_mongo=${AUDIT_MONGO:-mongodb://127.0.0.1:27017}
case "$fixture_mongo" in
  mongodb://127.0.0.1:*) ;;
  *) printf '%s\n' "Use a disposable loopback MongoDB." >&2; exit 1 ;;
esac
mongo_port=${fixture_mongo#mongodb://127.0.0.1:}
case "$mongo_port" in
  ''|*[!0-9]*) printf '%s\n' "Use a single numeric MongoDB port." >&2; exit 1 ;;
esac
test ! -f backend/.env
mkdir -p audit/artifacts

"$python_bin" audit/check_backend_restart.py --mongo "$fixture_mongo" > audit/artifacts/phase3-restart.log 2>&1
(
  cd backend
  export PYTHONPATH=.:tests:../audit TOKENIZERS_PARALLELISM=false OMP_NUM_THREADS=1
  export MONGODB_URI=mongodb://127.0.0.1:29731 MONGODB_DATABASE=citewise_phase3_fixture
  export JWT_SECRET=phase3-synthetic-signing-key-00000000000 GOOGLE_CLIENT_ID=fixture
  export CLOUDINARY_CLOUD_NAME=fixture CLOUDINARY_API_KEY=fixture CLOUDINARY_API_SECRET=fixture
  export ALLOWED_ORIGINS=https://audit.example SESSION_COOKIE_SECURE=true
  export CITEWISE_DEMO_MODE=false OPENROUTER_API_KEY='' TAVILY_API_KEY=''
  export STUDIO_OLLAMA_ENABLED=false STUDIO_GROQ_ENABLED=false STUDIO_GEMINI_ENABLED=false
  export ORCHESTRA_TEST_MONGO="$fixture_mongo" CITEWISE_TEST_MONGO_URI="$fixture_mongo" CITEWISE_RUN_OUTAGE_TEST=1

  "$python_bin" ../audit/check_dashboard_summary.py --mongo "$fixture_mongo" --expect-commands 1 \
    > ../audit/artifacts/phase3-dashboard-after.log 2>&1
  "$python_bin" -m unittest -v test_auth test_papers.PaperRepositoryTests \
    test_papers.PaperApiTests.test_owner_isolation_and_same_file_allowed_for_another_user \
    test_papers.PaperApiTests.test_embedding_failure_cleans_partial_vectors_and_allows_retry \
    test_telemetry.StartupLoggingTests test_telemetry.OperationalLoggingTests.test_authentication_failure_omits_credentials \
    test_orchestra.MongoRunTests test_orchestra.WorkerTests.test_dispatched_ollama_timeout_pauses_at_current_checkpoint \
    test_answer_quality_mongodb test_provider_outage > ../audit/artifacts/phase3-resilience.log 2>&1
  "$python_bin" -m unittest -v test_hosted_deepseek_contract > ../audit/artifacts/phase3-deepseek-contract.log 2>&1
)
"$python_bin" audit/check_frontend_boundary.py > audit/artifacts/phase3-frontend-boundary.log 2>&1
