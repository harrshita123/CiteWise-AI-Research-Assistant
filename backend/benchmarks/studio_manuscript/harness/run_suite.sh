#!/bin/zsh
# Sequential manuscript benchmark suite (local Ollama only, isolated databases).
# Exactly one isolated API runs at a time, so a worker of one engine never picks up another engine's job.
# Usage: run_suite.sh <plan file> <output dir>
# Plan lines: label|engine label|engine backend dir|database|storage dir|source project|owner email
set -u
PLAN=$1; OUT=$2; mkdir -p "$OUT"
REPO=${0:A:h}/../../../..
PY=$REPO/backend/.venv/bin/python
PORT=8031
ORIGINS=http://127.0.0.1:5191,http://localhost:5191,http://localhost:5180,http://127.0.0.1:5180
CURRENT=""

fingerprint() {  # working-tree fingerprint of an engine checkout (application code only)
  ( cd "$1/.." && { git diff HEAD -- backend/app frontend/src; git ls-files --others --exclude-standard backend/app frontend/src | sort | xargs cat; } 2>/dev/null ) | shasum -a 256 | cut -c1-16
}

start_api() {  # engine dir, database, storage
  local key="$1|$2|$3"
  [[ "$key" == "$CURRENT" ]] && return
  pkill -f "run_isolated_studio.py --port $PORT" ; sleep 4
  ( cd "$1" && nohup $PY scripts/run_isolated_studio.py --port $PORT --mongo mongodb://127.0.0.1:27017 --database "$2" \
      --storage "$3" --origins $ORIGINS > "$OUT/api-$(basename $(dirname $1))-$2.log" 2>&1 & )
  for i in {1..60}; do grep -q "Application startup complete" "$OUT"/api-*-"$2".log 2>/dev/null && break; sleep 2; done
  CURRENT=$key
  echo "$(date '+%H:%M:%S') api started: $key"
}

while IFS='|' read -r label engine dir db storage source email; do
  [[ -z "$label" || "$label" == \#* ]] && continue
  [[ -f "$OUT/$label.json" ]] && { echo "$(date '+%H:%M:%S') skip $label (result exists)"; continue; }
  start_api "$dir" "$db" "$storage"
  fp=$(fingerprint "$dir")
  echo "$(date '+%H:%M:%S') run $label ($engine, $fp) on $db/$source"
  CITEWISE_BENCH_DB=$db $PY "$REPO/backend/benchmarks/studio_manuscript/harness/compare.py" --api http://127.0.0.1:$PORT \
      --source-project "$source" --label "$label" --email "$email" --engine "$engine" --fingerprint "$fp" \
      --out "$OUT/$label.json" > "$OUT/$label.log" 2>&1
  echo "$(date '+%H:%M:%S') done $label exit=$? $(grep -o '"status": "[a-z_]*"' "$OUT/$label.log" | head -1)"
done < "$PLAN"
echo "$(date '+%H:%M:%S') suite finished"
