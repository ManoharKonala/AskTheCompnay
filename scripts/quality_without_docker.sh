#!/usr/bin/env bash
# Runs the live quality report where Docker is not available, such as a Kaggle notebook with a GPU.
#
#   bash scripts/quality_without_docker.sh llama3.1:8b qwen2.5:14b
#
# Installs PostgreSQL, Redis, Qdrant and Ollama directly, then runs the report once per model on an empty
# database. Results go to $OUT (default: the current directory) as quality_<model>.json and .log.
# Use sample documents only: these machines are not private.
set -euo pipefail

MODELS=("$@")
[ ${#MODELS[@]} -gt 0 ] || MODELS=("llama3.1:8b")
OUT=$(realpath "${OUT:-$PWD}")
WORK=${WORK:-/tmp/askthecompany}
REPO=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$WORK" "$OUT"
cd "$REPO"

# The same versions as docker-compose.yml. PostgreSQL and Redis come from apt, so theirs can differ.
QDRANT_VERSION=v1.15.4
OLLAMA_VERSION=v0.5.12

as_root() { if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi; }
as_postgres() { (cd / && as_root runuser -u postgres -- "$@"); }
wait_for() { # name, command...
  local name=$1; shift
  for _ in $(seq 60); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done
  echo "$name did not start" >&2
  tail -n 20 "$WORK"/*.log >&2 || true
  return 1
}

echo "== System packages"
export DEBIAN_FRONTEND=noninteractive
curl -fsSL https://packages.redis.io/gpg | as_root gpg --batch --yes --dearmor -o /usr/share/keyrings/redis.gpg
echo "deb [signed-by=/usr/share/keyrings/redis.gpg] https://packages.redis.io/deb $(. /etc/os-release && echo "$VERSION_CODENAME") main" |
  as_root tee /etc/apt/sources.list.d/redis.list >/dev/null
as_root apt-get update -qq
as_root apt-get install -y -qq --no-install-recommends \
  postgresql redis libgl1 libglib2.0-0 poppler-utils tesseract-ocr zstd >/dev/null

echo "== PostgreSQL, Redis, Qdrant, Ollama"
as_root service postgresql start
wait_for PostgreSQL pg_isready -h localhost
as_postgres psql -qc "DROP ROLE IF EXISTS askthecompany" 2>/dev/null || true
as_postgres psql -qc "CREATE ROLE askthecompany LOGIN CREATEDB PASSWORD 'test_password'" 2>/dev/null || true

as_root service redis-server stop >/dev/null 2>&1 || true
search_module=$(dpkg -L redis-server redis-tools 2>/dev/null | grep 'redisearch.so$' | head -n 1 || true)
[ -n "$search_module" ] || { echo "This Redis package has no search module" >&2; exit 1; }
redis-cli ping >/dev/null 2>&1 ||
  (cd "$WORK" && redis-server --port 6379 --save "" --daemonize yes --logfile "$WORK/redis.log" \
    --loadmodule "$search_module" >/dev/null)
wait_for Redis redis-cli ping

if [ ! -x "$WORK/qdrant" ]; then
  curl -fsSL "https://github.com/qdrant/qdrant/releases/download/$QDRANT_VERSION/qdrant-x86_64-unknown-linux-musl.tar.gz" |
    tar -xz -C "$WORK"
fi
# "cd &&" here would leave a shell holding this script's output open, and a notebook cell would never finish.
curl -fs localhost:6333/readyz >/dev/null 2>&1 || (cd "$WORK"; nohup ./qdrant >qdrant.log 2>&1 </dev/null &)
wait_for Qdrant curl -fs localhost:6333/readyz

if [ ! -x "$WORK/ollama/bin/ollama" ]; then
  mkdir -p "$WORK/ollama"
  curl -fsSL "https://github.com/ollama/ollama/releases/download/$OLLAMA_VERSION/ollama-linux-amd64.tgz" |
    tar -xz -C "$WORK/ollama"
fi
curl -fs localhost:11434/api/version >/dev/null 2>&1 ||
  (OLLAMA_MODELS="$WORK/models" nohup "$WORK/ollama/bin/ollama" serve >"$WORK/ollama.log" 2>&1 </dev/null &)
wait_for Ollama curl -fs localhost:11434/api/version

echo "== Python packages"
python3 -m pip install -q uv
[ -x "$WORK/venv/bin/python" ] || python3 -m uv venv -q --seed --python 3.11 "$WORK/venv"
# The locked CPU build of torch: the LLM is the slow part, and Ollama uses the GPU by itself.
python3 -m uv pip install -q --python "$WORK/venv/bin/python" -r requirements.lock \
  --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
"$WORK/venv/bin/python" -m spacy download en_core_web_sm -q

nvidia-smi -L 2>/dev/null || echo "No GPU found: every answer will take minutes."

export APP_ENV=dev POSTGRES_USER=askthecompany POSTGRES_PASSWORD=test_password POSTGRES_HOST=localhost
failed=0
for model in "${MODELS[@]}"; do
  name=${model//[^a-zA-Z0-9.]/_}
  db=quality_${name//./_}
  echo "== $model"
  curl -fsS localhost:11434/api/pull -d "{\"model\": \"$model\", \"stream\": false}" | grep -q '"status":"success"'
  # Start from nothing, so that an earlier model's documents and cached answers cannot help this one.
  as_postgres psql -qc "DROP DATABASE IF EXISTS \"$db\""
  as_postgres psql -qc "CREATE DATABASE \"$db\" OWNER askthecompany"
  curl -fsS -X DELETE localhost:6333/collections/ask_the_company >/dev/null
  redis-cli flushall >/dev/null
  POSTGRES_DB=$db MODEL_NAME=$model "$WORK/venv/bin/python" -m tests.quality_report \
    --json "$OUT/quality_$name.json" 2>&1 | tee "$OUT/quality_$name.log" || failed=1
  "$WORK/ollama/bin/ollama" ps || true
done
exit $failed
