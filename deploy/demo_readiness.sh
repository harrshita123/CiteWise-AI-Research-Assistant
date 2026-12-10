#!/bin/bash
# Demo readiness check for CiteWise. Read-only and uses no model inference.
# Usage: deploy/demo_readiness.sh root@<vps address>
# Checks the Mac (Ollama, models, tunnel agent) and the VPS (tunnel, API, database, embedding model, effective models,
# release versions, AI jobs and recent scheduler refusals). Prints counts and model names only, never documents or secrets.
set -u
VPS="${1:?usage: demo_readiness.sh root@<vps address>}"
problems=0
ok() { printf '  ok    %s\n' "$1"; }
bad() { printf '  FAIL  %s\n' "$1"; problems=$((problems + 1)); }
note() { printf '  note  %s\n' "$1"; }

echo "Mac"
if tags=$(curl -fsS -m 5 http://127.0.0.1:11434/api/tags 2>/dev/null); then
  models=$(printf '%s' "$tags" | python3 -c 'import json,sys; print(" ".join(m["name"] for m in json.load(sys.stdin)["models"]))')
  ok "Ollama answers; installed: $models"
  for model in qwen3:4b-instruct deepseek-r1:8b; do
    case " $models " in *" $model "*) ;; *) bad "model $model is not installed";; esac
  done
  loaded=$(curl -fsS -m 5 http://127.0.0.1:11434/api/ps | python3 -c 'import json,sys; rows=json.load(sys.stdin)["models"]; print(", ".join("%s (%.1f GB)" % (m["name"], m["size_vram"] / 2**30) for m in rows) or "none")')
  note "loaded in memory (loaded is not the same as busy): $loaded"
  case "$loaded" in *qwen3:4b-instruct*) ;; *) note "qwen3:4b-instruct is not loaded: the first question also loads it; ask a warm-up question a few minutes before";; esac
  previews=$(pgrep -f run_isolated_studio.py | wc -l | tr -d ' ')
  [ "$previews" = 0 ] || note "$previews local CiteWise preview server(s) are running on this Mac and share Ollama with production: avoid using them during the demo"
else
  bad "Ollama is not answering on 127.0.0.1:11434"
fi
if launchctl list 2>/dev/null | grep -q io.citewise.ollama-tunnel; then ok "tunnel agent is loaded"; else bad "tunnel agent io.citewise.ollama-tunnel is not loaded"; fi

echo "VPS ($VPS)"
report=$(ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS" 'bash -s' <<'REMOTE'
set -u
tags=$(curl -fsS -m 8 http://127.0.0.1:11435/api/tags 2>/dev/null) && echo "tunnel=$(printf '%s' "$tags" | python3 -c 'import json,sys; print(",".join(m["name"] for m in json.load(sys.stdin)["models"]))')" || echo "tunnel=down"
echo "service=$(systemctl is-active citewise)"
echo "health=$(curl -fsS -m 5 http://127.0.0.1:8000/health 2>/dev/null || echo down)"
echo "ready=$(curl -fsS -m 5 http://127.0.0.1:8000/ready 2>/dev/null || echo down)"
pid=$(systemctl show citewise -p MainPID --value)
for name in STUDIO_OLLAMA_MODEL STUDIO_REFINE_OLLAMA_MODEL RESEARCH_QA_OLLAMA_MODEL STORAGE_DIRECTORY; do
  echo "env_$name=$(tr '\0' '\n' < /proc/$pid/environ 2>/dev/null | sed -n "s/^$name=//p" | tr -d '"')"
done
storage=$(tr '\0' '\n' < /proc/$pid/environ 2>/dev/null | sed -n 's/^STORAGE_DIRECTORY=//p' | tr -d '"')
[ -f "${storage:-/var/lib/citewise}/models/all-MiniLM-L6-v2/onnx/model.onnx" ] && echo "embedding=installed" || echo "embedding=missing"
echo "backend_release=$(systemctl show citewise -p WorkingDirectory --value | grep -oE '[0-9a-f]{40}' | cut -c1-7)"
echo "frontend_release=$(grep -oE 'citewise-releases/[0-9a-f]{40}/frontend' /etc/caddy/Caddyfile | head -1 | grep -oE '[0-9a-f]{40}' | cut -c1-7)"
since=$(date -u -d '-30 min' '+%Y-%m-%d %H:%M:%S')
logs=$(journalctl -u citewise --since "$since" --no-pager -o cat 2>/dev/null)
echo "refused_or_expired_30min=$(printf '%s' "$logs" | grep -cE 'admission.*outcome=(refused|expired)')"
echo "questions_30min=$(printf '%s' "$logs" | grep -c 'Research request summary')"
echo "jobs_started_30min=$(printf '%s' "$logs" | grep -c 'Orchestra job start')"
# Active and queued AI jobs in the database (counts only).
release=$(systemctl show citewise -p WorkingDirectory --value)
cd "$release" 2>/dev/null && set -a && for f in /etc/citewise/*.env; do . "$f"; done 2>/dev/null && set +a && \
  /opt/citewise/backend/.venv/bin/python - <<'PY' 2>/dev/null || echo "jobs=unknown"
from app.config import get_settings
from pymongo import MongoClient
settings = get_settings()
db = MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=5000)[settings.mongodb_database]
counts = {status: db.orchestra_runs.count_documents({"status": status}) for status in ("pending", "running")}
print(f"jobs=pending:{counts['pending']},running:{counts['running']}")
PY
REMOTE
)
value() { printf '%s\n' "$report" | sed -n "s/^$1=//p"; }
case "$(value tunnel)" in *qwen3:4b-instruct*deepseek-r1:8b*|*deepseek-r1:8b*qwen3:4b-instruct*) ok "tunnel reaches Ollama; models: $(value tunnel)";; *) bad "tunnel: $(value tunnel)";; esac
[ "$(value service)" = active ] && ok "service active" || bad "service: $(value service)"
case "$(value health)" in *ok*) ok "API health";; *) bad "API health: $(value health)";; esac
case "$(value ready)" in *ready*) ok "MongoDB ready";; *) bad "readiness: $(value ready)";; esac
[ "$(value embedding)" = installed ] && ok "embedding model installed" || bad "embedding model missing (meaning checks will be skipped)"
[ "$(value env_RESEARCH_QA_OLLAMA_MODEL)" = qwen3:4b-instruct ] && ok "Research Q&A model: qwen3:4b-instruct" || bad "Research Q&A model: $(value env_RESEARCH_QA_OLLAMA_MODEL)"
[ "$(value env_STUDIO_REFINE_OLLAMA_MODEL)" = qwen3:4b-instruct ] && ok "Refine & Polish model: qwen3:4b-instruct" || bad "Refine model: $(value env_STUDIO_REFINE_OLLAMA_MODEL)"
[ "$(value env_STUDIO_OLLAMA_MODEL)" = deepseek-r1:8b ] && ok "manuscript writing model: deepseek-r1:8b" || bad "writing model: $(value env_STUDIO_OLLAMA_MODEL)"
note "release: backend $(value backend_release), frontend $(value frontend_release)"
[ "$(value backend_release)" = "$(value frontend_release)" ] || bad "backend and frontend releases differ"
jobs=$(value jobs); note "AI jobs in the database: ${jobs:-unknown}"
case "$jobs" in *running:0*) ;; unknown|"") note "job counts unavailable";; *) note "a writing job is running: Research answers will wait for it";; esac
refused=$(value refused_or_expired_30min); [ "${refused:-0}" = 0 ] && ok "no refused or expired model requests in 30 min" || note "$refused model requests refused or expired in 30 min"
note "last 30 min: $(value questions_30min) questions, $(value jobs_started_30min) writing or refine jobs"

echo
if [ "$problems" -eq 0 ]; then echo "READY for a live demonstration."; else echo "NOT READY: $problems problem(s) above."; fi
exit "$problems"
