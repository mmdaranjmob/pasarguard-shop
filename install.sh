#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [[ ! -f compose.yaml || ! -f Dockerfile ]]; then
  printf '%s\n' 'Run install.sh from the cloned pasarguard-shop repository.' >&2
  exit 1
fi
if (( EUID != 0 )); then
  printf '%s\n' 'Run: sudo bash install.sh' >&2
  exit 1
fi
if [[ ! -t 0 ]]; then
  printf '%s\n' 'Run the installer in an interactive terminal.' >&2
  exit 1
fi
source /etc/os-release
if [[ "${ID:-}" != ubuntu ]]; then
  printf '%s\n' 'This installer is for Ubuntu.' >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  apt-get update
  if ! apt-cache show docker-compose-v2 >/dev/null 2>&1; then
    apt-get install -y software-properties-common
    add-apt-repository -y universe
    apt-get update
  fi
  if command -v docker >/dev/null 2>&1; then
    if dpkg-query -W -f='${Status}' docker-ce 2>/dev/null | grep -q 'install ok installed'; then
      apt-get install -y docker-compose-plugin
    else
      apt-get install -y docker-compose-v2
    fi
  else
    apt-get install -y docker.io docker-compose-v2
  fi
  systemctl enable --now docker
fi
docker info >/dev/null

trim_prompt_input() {
  local LC_ALL=C.UTF-8
  local padding input=$1
  # Trim whitespace and invisible direction markers that can accompany pasted text.
  printf -v padding '%b' ' \t\r\u00a0\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff'
  input=${input#"${input%%[!$padding]*}"}
  printf '%s' "${input%"${input##*[!$padding]}"}"
}

read_store_domain() {
  local input
  local hostname_pattern='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$'
  while IFS= read -er -p 'Public store domain (e.g. shop.example.com): ' input; do
    input=$(trim_prompt_input "$input")
    input=${input,,}
    input=${input#https://}
    input=${input#http://}
    input=${input%/}
    if [[ ${#input} -le 253 && "$input" =~ $hostname_pattern ]]; then
      domain=$input
      return 0
    fi
    printf '%s\n' 'Enter a valid domain, for example shop.example.com, without a port or path.' >&2
  done
  printf '%s\n' 'No domain was provided. Run the installer again in an interactive terminal.' >&2
  return 1
}

read_panel_url() {
  local input
  local panel_pattern='^https?://([A-Za-z0-9.-]+|\[[a-fA-F0-9:]+\])(:[0-9]+)?(/[A-Za-z0-9._~/%-]*)?$'
  while IFS= read -er -p 'PasarGuard API base URL (e.g. https://panel.example.com): ' input; do
    input=$(trim_prompt_input "$input")
    case "$input" in
      *://*) ;;
      *) input="https://$input" ;;
    esac
    if [[ "$input" =~ $panel_pattern ]]; then
      panel=${input%/}
      return 0
    fi
    printf '%s\n' 'Enter a valid PasarGuard base URL, for example https://panel.example.com:2087. Omit credentials, query strings and fragments.' >&2
  done
  printf '%s\n' 'No PasarGuard URL was provided. Run the installer again in an interactive terminal.' >&2
  return 1
}

if [[ ! -f .env ]]; then
  read_store_domain
  read_panel_url
  read -r -s -p 'PasarGuard API key: ' api_key
  printf '\n'
  if [[ ! "$api_key" =~ ^[A-Za-z0-9._-]+$ ]]; then
    printf '%s\n' 'Enter a valid nonempty PasarGuard API key.' >&2
    exit 1
  fi
  read -r -p 'Telegram bot username (leave blank to configure later): ' bot_name
  bot_name="${bot_name#@}"
  bot_token=''
  profiles=''
  if [[ -n "$bot_name" ]]; then
    read -r -s -p 'Telegram bot token: ' bot_token
    printf '\n'
    if [[ ! "$bot_name" =~ ^[A-Za-z0-9_]+$ || ! "$bot_token" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]]; then
      printf '%s\n' 'Invalid Telegram bot username or token.' >&2
      exit 1
    fi
    profiles='telegram'
  fi
  read -r -p "Use automatic HTTPS with Let's Encrypt (Caddy on ports 80/443)? [Y/n]: " use_caddy
  if [[ "${use_caddy,,}" != n && "${use_caddy,,}" != no ]]; then
    profiles="${profiles:+$profiles,}https"
    if command -v ss >/dev/null 2>&1 && ss -H -ltn '( sport = :80 or sport = :443 )' | grep -q .; then
      printf '%s\n' 'Ports 80/443 are in use. Rerun and choose existing reverse proxy mode.' >&2
      exit 1
    fi
  fi
  if ! command -v openssl >/dev/null 2>&1; then
    apt-get install -y openssl
  fi
  django_key="$(openssl rand -hex 48)"
  database_key="$(openssl rand -hex 32)"
  temporary_env="$(mktemp .env.XXXXXX)"
  trap 'rm -f -- "$temporary_env"' EXIT
  cat > "$temporary_env" <<CONFIG
STORE_DOMAIN=$domain
PUBLIC_URL=https://$domain
DJANGO_ALLOWED_HOSTS=$domain
DJANGO_SECRET_KEY=$django_key
POSTGRES_PASSWORD=$database_key
PASARGUARD_URL=$panel
PASARGUARD_API_KEY=$api_key
TELEGRAM_BOT_USERNAME=$bot_name
TELEGRAM_BOT_TOKEN=$bot_token
SHOP_LOCAL_PORT=18080
COMPOSE_PROFILES=$profiles
CONFIG
  mv -- "$temporary_env" .env
  trap - EXIT
  unset api_key bot_token django_key database_key
fi

chmod 600 .env
read -r -p 'Initial owner username [owner]: ' owner
owner="${owner:-owner}"
docker compose build web
docker compose up -d --wait db
docker compose run --rm --no-deps migrate
docker compose run --rm --no-deps web python manage.py createowner -- "$owner"
docker compose up -d --wait
docker compose ps
public_url="$(sed -n 's/^PUBLIC_URL=//p' .env)"
printf 'Store URL: %s\n' "$public_url"
