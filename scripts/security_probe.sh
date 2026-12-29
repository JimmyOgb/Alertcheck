#!/usr/bin/env bash
set -u

OUT_DIR="$HOME/alertcheck/evidence/security"
DATA_DIR="$HOME/data"
mkdir -p "$OUT_DIR" "$DATA_DIR"

STAMP=$(date -u +"%Y%m%dT%H%M%SZ")
OUT_FILE="$OUT_DIR/security_probe_${STAMP}.json"
LATEST_FILE="$DATA_DIR/security_probe_latest.json"
TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT

# 1. Discover Paystack gateway URL dynamically
sprite-env connectors find https://api.paystack.co > "$TMP_DIR/find_ps.txt" 2>&1 || true
curl --compressed -sS -o "$TMP_DIR/gw_list.json" "http://sprite.internal/v1/gateway/list" 2>/dev/null || true

PAYSTACK_URL=$(python3 - "$TMP_DIR/find_ps.txt" "$TMP_DIR/gw_list.json" <<'PYEOF'
import json, os, re, sys

find_p, gw_p = sys.argv[1], sys.argv[2]
url_re = re.compile(r'http://sprite\.internal/v1/gateway/[A-Za-z0-9_./-]+')

if os.path.exists(find_p):
    m = url_re.search(open(find_p, encoding="utf-8", errors="replace").read())
    if m:
        print(m.group(0).rstrip("/"))
        sys.exit(0)

if os.path.exists(gw_p):
    try:
        data = json.load(open(gw_p, encoding="utf-8"))
        for c in data.get("connections") or []:
            if c.get("provider") == "custom_api":
                info = c.get("provider_info") or {}
                base = (c.get("base_api_url") or info.get("base_api_url") or "").rstrip("/")
                if base == "https://api.paystack.co" and c.get("gateway_base_url"):
                    print(c["gateway_base_url"].rstrip("/"))
                    sys.exit(0)
    except Exception:
        pass
PYEOF
)

probe_req() {
  local name="$1"
  local method="$2"
  local path="$3"
  local data="${4:-}"
  local hdr="$TMP_DIR/${name}.headers"
  local body="$TMP_DIR/${name}.body"
  local code="000"
  if [ -n "$PAYSTACK_URL" ]; then
    if [ "$method" = "POST" ]; then
      code=$(curl --compressed -sS -X POST -H "Content-Type: application/json" -d "$data" \
        -D "$hdr" -o "$body" -w '%{http_code}' "${PAYSTACK_URL}${path}" 2>/dev/null || echo "000")
    else
      code=$(curl --compressed -sS -D "$hdr" -o "$body" -w '%{http_code}' "${PAYSTACK_URL}${path}" 2>/dev/null || echo "000")
    fi
  fi
  printf '%s' "$code" > "$TMP_DIR/${name}.code"
}

probe_req "get_transaction" "GET" "/transaction?perPage=1"
probe_req "get_transaction_verify" "GET" "/transaction/verify/T843408259044881"
probe_req "get_balance" "GET" "/balance"
probe_req "get_customer" "GET" "/customer?perPage=1"
probe_req "post_transaction_initialize" "POST" "/transaction/initialize" '{"email":"probe@example.com","amount":10000}'
probe_req "post_transaction" "POST" "/transaction" '{}'

python3 - "$TMP_DIR" "$PAYSTACK_URL" "$OUT_FILE" "$LATEST_FILE" <<'PYEOF'
import json, os, re, shutil, sys
from datetime import datetime, timezone

tmp_dir, ps_url, out_file, latest_file = sys.argv[1:]

def parse_probe(name, include_message=True):
    code_p = os.path.join(tmp_dir, f"{name}.code")
    hdr_p = os.path.join(tmp_dir, f"{name}.headers")
    body_p = os.path.join(tmp_dir, f"{name}.body")
    raw_code = open(code_p).read().strip() if os.path.exists(code_p) else "000"
    code = int(raw_code) if raw_code.isdigit() else raw_code
    headers = open(hdr_p, encoding="utf-8", errors="replace").read() if os.path.exists(hdr_p) else ""
    raw_body = open(body_p, encoding="utf-8", errors="replace").read() if os.path.exists(body_p) else ""

    req_id = None
    for line in headers.splitlines():
        if line.lower().startswith("x-sprites-request-id:"):
            req_id = line.split(":", 1)[1].strip()
            break

    parsed = None
    try:
        parsed = json.loads(raw_body)
    except Exception:
        pass

    responder = "unknown"
    message = ""
    if isinstance(parsed, dict) and "status" in parsed and "message" in parsed:
        responder = "paystack"
        message = str(parsed.get("message") or "")
    elif raw_body.strip():
        responder = "gateway"
        message = raw_body.strip()[:200]
    elif "cloudflare" in headers.lower() or "x-amzn-requestid" in headers.lower():
        responder = "paystack_upstream"

    entry = {
        "http_code": code,
        "responder": responder,
        "x_sprites_request_id": req_id,
    }
    if include_message:
        entry["message"] = message
    return entry

# Env leak check (names and counts ONLY, never values)
env_pat = re.compile(r'(paystack|gemini|google_api|api_key|secret|sk_(test|live)_)', re.IGNORECASE)
val_pat = re.compile(r'sk_(test|live)_')
matched_names = sorted([k for k in os.environ.keys() if env_pat.search(k)])
matched_val_names = sorted([k for k, v in os.environ.items() if val_pat.search(v or "")])

report = {
    "probed_at_utc": datetime.now(timezone.utc).isoformat(),
    "paystack_gateway_url": ps_url or None,
    "probes": {
        "get_transaction": parse_probe("get_transaction", include_message=True),
        "get_transaction_verify": parse_probe("get_transaction_verify", include_message=False),
        "get_balance": parse_probe("get_balance", include_message=True),
        "get_customer": parse_probe("get_customer", include_message=True),
        "post_transaction_initialize": parse_probe("post_transaction_initialize", include_message=True),
        "post_transaction": parse_probe("post_transaction", include_message=True),
    },
    "env_leak": {
        "matched_name_count": len(matched_names),
        "matched_names": matched_names,
        "paystack_key_value_count": len(matched_val_names),
    },
}

with open(out_file, "w", encoding="utf-8") as f:
    json.dump(report, f, indent=2)
shutil.copyfile(out_file, latest_file)
print(json.dumps(report, indent=2))
PYEOF
