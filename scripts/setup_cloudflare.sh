#!/usr/bin/env bash
# One-time setup of the free Cloudflare Worker that hosts the phone report.
# Safe to run again: it reuses the database, photo store and access key it finds.
set -euo pipefail
cd "$(dirname "$0")/../worker"
command -v npm >/dev/null || { echo "Install Node.js first (https://nodejs.org)"; exit 1; }
PY=$(command -v python3)
npm install --silent

if npx wrangler whoami 2>&1 | grep -qi "not authenticated"; then npx wrangler login; fi

# 1. Database: reuse the "sagasu" D1 database if it exists
d1_id() { npx wrangler d1 list --json 2>/dev/null | "$PY" -c 'import json,sys
try: print(next(d["uuid"] for d in json.load(sys.stdin) if d["name"]=="sagasu"))
except Exception: pass'; }
ID=$(d1_id)
if [ -z "$ID" ]; then
  npx wrangler d1 create sagasu
  ID=$(d1_id)
fi
[ -n "$ID" ] || { echo "Couldn't find or create the D1 database; see the messages above."; exit 1; }
echo "Database: sagasu ($ID)"

# 2. Photo store: R2 if it's enabled on the account, otherwise photos go in the database
USE_R2=0
if npx wrangler r2 bucket list 2>/dev/null | grep -q "sagasu-photos"; then
  USE_R2=1
elif npx wrangler r2 bucket create sagasu-photos >/dev/null 2>&1; then
  USE_R2=1
fi
if [ "$USE_R2" = 1 ]; then echo "Photos: R2 bucket sagasu-photos"
else echo "Photos: stored in the database (R2 isn't enabled on this Cloudflare account, which is fine)"; fi

# 3. A generated config with the real ids, so the tracked wrangler.toml never changes
"$PY" - "$ID" "$USE_R2" <<'PY'
import re, sys
db_id, use_r2 = sys.argv[1], sys.argv[2] == "1"
s = open("wrangler.toml").read()
s = re.sub(r'database_id = "[^"]*"', f'database_id = "{db_id}"', s)
if not use_r2:
    s = re.sub(r'\[\[r2_buckets\]\]\nbinding = "IMAGES"\nbucket_name = "[^"]*"\n', "", s)
open("wrangler.generated.toml", "w").write(s)
PY
W="npx wrangler --config wrangler.generated.toml"

# 4. Tables (CREATE IF NOT EXISTS, so re-running changes nothing that exists)
$W d1 execute sagasu --remote --file=schema.sql --yes

# 5. Deploy
OUT=$($W deploy 2>&1) || { echo "$OUT"; echo; echo "Deploy failed; see the message above."; exit 1; }
echo "$OUT" | tail -5
URL=$(echo "$OUT" | grep -Eo 'https://[a-z0-9.-]+\.workers\.dev' | head -1)
[ -n "$URL" ] || { echo "Deployed, but couldn't read the address. Find it under Workers & Pages in the Cloudflare dashboard."; }

# 6. Access key: keep the one already in .env
ENV=../.env
[ -f "$ENV" ] || cp ../.env.example "$ENV"
TOKEN=$(grep -E '^SAGASU_TOKEN=.+' "$ENV" | cut -d= -f2- || true)
[ -n "$TOKEN" ] || TOKEN=$("$PY" -c "import secrets;print(secrets.token_urlsafe(24))")
echo "$TOKEN" | $W secret put SAGASU_TOKEN >/dev/null
"$PY" - "$ENV" "$URL" "$TOKEN" <<'PY'
import sys, re
path, url, token = sys.argv[1:]
s = open(path).read()
for k, v in (("SAGASU_WORKER_URL", url), ("SAGASU_TOKEN", token)):
    if not v:
        continue
    s = re.sub(rf"^{k}=.*$", f"{k}={v}", s, flags=re.M) if re.search(rf"^{k}=", s, re.M) else s.rstrip("\n") + f"\n{k}={v}\n"
open(path, "w").write(s)
PY
echo
echo "Done."
echo "Report address: ${URL:-see the Cloudflare dashboard}"
echo "Access key (type it once on your phone; it's also saved in .env): $TOKEN"
