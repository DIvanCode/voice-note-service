#!/usr/bin/env bash
set -euo pipefail

repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo_dir"

profile=cpu
case "${1:-}" in
  "") ;;
  --gpu) profile=gpu ;;
  -h|--help)
    printf 'Usage: %s [--gpu]\n' "$0"
    exit 0
    ;;
  *)
    printf 'Unknown option: %s\n' "$1" >&2
    exit 2
    ;;
esac

for command_name in docker curl; do
  if ! command -v "$command_name" >/dev/null 2>&1; then
    printf 'Install %s before running this script.\n' "$command_name" >&2
    exit 1
  fi
done
if ! docker compose version >/dev/null 2>&1; then
  printf 'Docker Compose plugin is required.\n' >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  printf 'Docker is not running or this user cannot access it.\n' >&2
  exit 1
fi

umask 077
if [[ ! -f .env ]]; then
  cp .env.example .env
  printf 'Created .env from .env.example.\n'
fi
chmod 600 .env

env_value() {
  local value
  value=$(sed -n "s/^${1}=//p" .env | tail -n 1 | tr -d '\r')
  value=${value#\"}
  value=${value%\"}
  value=${value#\'}
  value=${value%\'}
  printf '%s' "$value"
}

token=$(env_value TELEGRAM_BOT_TOKEN)
if [[ -z "$token" ]]; then
  if [[ ! -t 0 ]]; then
    printf 'Set TELEGRAM_BOT_TOKEN in .env and run this script again.\n' >&2
    exit 1
  fi
  read -r -s -p 'Telegram bot token: ' token
  printf '\n'
  if [[ -z "$token" || "$token" == *$'\n'* ]]; then
    printf 'Telegram bot token cannot be empty.\n' >&2
    exit 1
  fi

  env_temp=$(mktemp "$repo_dir/.env.XXXXXX")
  token_written=0
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ "$line" == TELEGRAM_BOT_TOKEN=* ]]; then
      printf 'TELEGRAM_BOT_TOKEN=%s\n' "$token" >> "$env_temp"
      token_written=1
    else
      printf '%s\n' "$line" >> "$env_temp"
    fi
  done < .env
  if [[ "$token_written" -eq 0 ]]; then
    printf 'TELEGRAM_BOT_TOKEN=%s\n' "$token" >> "$env_temp"
  fi
  mv "$env_temp" .env
  chmod 600 .env
fi
unset token

model_file=$(env_value MODEL_FILE)
model_file=${model_file:-Qwen3-8B-Q4_K_M.gguf}
if [[ ! "$model_file" =~ ^[[:alnum:]_.-]+\.gguf$ ]]; then
  printf 'MODEL_FILE must be a GGUF filename inside extractor/models/.\n' >&2
  exit 1
fi

mkdir -p extractor/models
chmod 755 extractor/models
model_path="extractor/models/$model_file"
if [[ ! -s "$model_path" ]]; then
  case "$model_file" in
    Qwen3-8B-Q4_K_M.gguf)
      model_repo=Qwen3-8B-GGUF
      model_sha256=d98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785
      ;;
    Qwen3-0.6B-Q8_0.gguf)
      model_repo=Qwen3-0.6B-GGUF
      model_sha256=
      ;;
    *)
      printf 'Copy %s to %s and run this script again.\n' "$model_file" "$model_path" >&2
      exit 1
      ;;
  esac
  printf 'Downloading %s...\n' "$model_file"
  partial_path=$(mktemp "${model_path}.XXXXXX.part")
  trap 'rm -f -- "$partial_path"' EXIT
  curl --fail --location --retry 3 --output "$partial_path" \
    "https://huggingface.co/Qwen/$model_repo/resolve/main/$model_file?download=true"
  if [[ -n "$model_sha256" ]]; then
    printf '%s  %s\n' "$model_sha256" "$partial_path" | sha256sum --check --status
  elif [[ $(stat -c %s "$partial_path") -lt 100000000 ]]; then
    printf 'The downloaded model file is unexpectedly small.\n' >&2
    exit 1
  fi
  mv "$partial_path" "$model_path"
  trap - EXIT
fi
chmod 644 "$model_path"

compose_files=(-f compose.yaml)
if [[ "$profile" == gpu ]]; then
  compose_files+=(-f compose.cuda.yaml)
fi

docker compose "${compose_files[@]}" config --quiet
docker compose "${compose_files[@]}" pull llama
# PostgreSQL and CRM are now dependencies even when notes are sent externally.
for secret in POSTGRES_PASSWORD CRM_LOCAL_API_KEY CRM_AUTH_API_KEY; do
  if [[ -z "$(env_value "$secret")" ]]; then
    printf 'Set %s in .env before deploying CRM.\n' "$secret" >&2
    exit 1
  fi
done
docker compose "${compose_files[@]}" up -d --build bot
docker compose "${compose_files[@]}" ps
printf '\nCRM and bot started. Create the first admin: docker compose exec crm python -m crm.cli create-admin --login admin\n'
printf 'To view logs: docker compose %s logs -f bot crm llama\n' "${compose_files[*]}"
