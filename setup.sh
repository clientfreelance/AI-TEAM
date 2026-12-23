#!/usr/bin/env bash
# One-command setup: writes .env (asking only for what cannot be generated) and starts everything.
set -euo pipefail
cd "$(dirname "$0")"

docker compose version >/dev/null 2>&1 || { echo "Install Docker first: https://docs.docker.com/get-docker/"; exit 1; }

if [ ! -f .env ]; then
  read -rp "Your email (to sign in): " email
  while :; do
    read -rsp "Choose a password (12+ characters, no single quotes): " password; echo
    [[ ${#password} -ge 12 && $password != *\'* ]] && break
  done
  read -rsp "Anthropic API key (input is hidden): " key; echo
  [[ -n $key && $key != *\'* ]] || { echo "An API key is required."; exit 1; }

  umask 077
  {
    grep -Ev '^(POSTGRES_PASSWORD|SECRET_KEY|ENCRYPTION_KEY|FOUNDER_EMAIL|FOUNDER_PASSWORD|ANTHROPIC_API_KEY)=' .env.example
    echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)"
    echo "SECRET_KEY=$(openssl rand -hex 32)"
    echo "ENCRYPTION_KEY=$(openssl rand -base64 32 | tr '+/' '-_')"
    echo "FOUNDER_EMAIL='$email'"
    echo "FOUNDER_PASSWORD='$password'"
    echo "ANTHROPIC_API_KEY='$key'"
  } > .env.tmp
  mv .env.tmp .env
fi

docker compose up -d --build

echo "Waiting for the workforce to start..."
for _ in $(seq 60); do
  if curl -fs --noproxy '*' http://localhost:3000/api/health 2>/dev/null | grep -q '"scheduler_alive":true'; then
    echo "Running. Open http://localhost:3000 and sign in."
    exit 0
  fi
  sleep 3
done
echo "Not healthy yet. See: docker compose logs"
exit 1
