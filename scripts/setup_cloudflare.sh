#!/usr/bin/env bash
# One-time setup of the free Cloudflare Worker that hosts the phone report.
set -euo pipefail
cd "$(dirname "$0")/../worker"
command -v npm >/dev/null || { echo "Install Node.js first (https://nodejs.org)"; exit 1; }
npm install --silent
npx wrangler login

if grep -q REPLACE_WITH_D1_ID wrangler.toml; then
  ID=$(npx wrangler d1 create sagasu 2>&1 | grep -Eo '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | head -1)
  [ -n "$ID" ] || { echo "Couldn't create the D1 database; see the message above."; exit 1; }
  sed -i.bak "s/REPLACE_WITH_D1_ID/$ID/" wrangler.toml && rm wrangler.toml.bak
fi
npx wrangler d1 execute sagasu --remote --file=schema.sql
npx wrangler r2 bucket create sagasu-photos || true   # fine if it already exists

URL=$(npx wrangler deploy 2>&1 | tee /dev/stderr | grep -Eo 'https://[a-z0-9.-]+\.workers\.dev' | head -1)
TOKEN=$(grep -E '^SAGASU_TOKEN=.+' ../.env 2>/dev/null | cut -d= -f2- || true)
[ -n "$TOKEN" ] || TOKEN=$(python3 -c "import secrets;print(secrets.token_urlsafe(24))")
echo "$TOKEN" | npx wrangler secret put SAGASU_TOKEN

ENV=../.env
[ -f "$ENV" ] || cp ../.env.example "$ENV"
python3 - "$ENV" "$URL" "$TOKEN" <<'PY'
import sys, re
path, url, token = sys.argv[1:]
s = open(path).read()
for k, v in (("SAGASU_WORKER_URL", url), ("SAGASU_TOKEN", token)):
    s = re.sub(rf"^{k}=.*$", f"{k}={v}", s, flags=re.M) if re.search(rf"^{k}=", s, re.M) else s + f"\n{k}={v}\n"
open(path, "w").write(s)
PY
echo
echo "Report address: $URL"
echo "Access key (type it once on your phone; it's also saved in .env): $TOKEN"
