#!/usr/bin/env bash
set -u

INPUT_REF="${1:-}"
OUT_DIR="$HOME/alertcheck/evidence/phase0"
RAW_DIR="$OUT_DIR/raw"
mkdir -p "$RAW_DIR"
rm -rf "$OUT_DIR"
mkdir -p "$RAW_DIR"

FALLBACK_PAYSTACK_URL="http://sprite.internal/v1/gateway/custom_api/9bKNjXnE4Whg6wextAY6dA"
PAYSTACK_USED_FALLBACK="false"

# a. Gateway discovery
GW_LIST_CODE=$(curl --compressed -sS -D "$RAW_DIR/gateway_list.headers" -o "$RAW_DIR/gateway_list.json" -w '%{http_code}' "http://sprite.internal/v1/gateway/list" 2>"$RAW_DIR/gateway_list.err" || echo "000")

jq 'keys' "$RAW_DIR/gateway_list.json" > "$OUT_DIR/gateway_list_keys.json" 2>"$RAW_DIR/gateway_keys.err" || echo "[]" > "$OUT_DIR/gateway_list_keys.json"
jq 'del(.available)' "$RAW_DIR/gateway_list.json" > "$OUT_DIR/gateway_connected.json" 2>"$RAW_DIR/gateway_connected.err" || echo "{}" > "$OUT_DIR/gateway_connected.json"

sprite-env connectors find https://api.paystack.co > "$OUT_DIR/sprite_env_paystack.txt" 2>&1 || true
sprite-env connectors find gemini > "$OUT_DIR/sprite_env_gemini.txt" 2>&1 || true
sprite-env connectors list > "$RAW_DIR/sprite_env_list.txt" 2>&1 || true

# Dynamically parse PAYSTACK_URL and GEMINI_URL from sprite-env outputs and gateway_connected.json
eval "$(python3 - "$OUT_DIR" "$FALLBACK_PAYSTACK_URL" <<'PYEOF'
import json, os, re, shlex, sys

out_dir, fallback_ps = sys.argv[1], sys.argv[2]

def read_text(name):
    p = os.path.join(out_dir, name)
    return open(p, "r", encoding="utf-8", errors="replace").read() if os.path.exists(p) else ""

gw_url_re = re.compile(r'http://sprite\.internal/v1/gateway/[A-Za-z0-9_./-]+')

def find_url_in_text(text):
    m = gw_url_re.search(text)
    return m.group(0).rstrip("/") if m else ""

ps_url = find_url_in_text(read_text("sprite_env_paystack.txt"))
gem_url = find_url_in_text(read_text("sprite_env_gemini.txt"))

# Also inspect gateway_connected.json if either is missing
try:
    conn = json.loads(read_text("gateway_connected.json") or "{}")
except Exception:
    conn = {}

def walk_entries(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk_entries(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_entries(v)

if not ps_url or not gem_url:
    for entry in walk_entries(conn):
        blob = json.dumps(entry).lower()
        urls = gw_url_re.findall(json.dumps(entry))
        cand = ""
        if urls:
            cand = urls[0].rstrip("/")
        else:
            # Look for provider/type + id or url/base_url/gateway_url
            for k in ("gateway_url", "base_url", "url", "proxy_url", "endpoint"):
                val = entry.get(k)
                if isinstance(val, str) and "sprite.internal/v1/gateway" in val:
                    cand = val.rstrip("/")
                    break
            if not cand and entry.get("provider") and entry.get("id"):
                cand = f"http://sprite.internal/v1/gateway/{entry['provider']}/{entry['id']}"
            elif not cand and entry.get("type") and entry.get("id"):
                cand = f"http://sprite.internal/v1/gateway/{entry['type']}/{entry['id']}"
        if cand:
            if not ps_url and ("paystack" in blob or "api.paystack.co" in blob):
                ps_url = cand
            if not gem_url and "gemini" in blob:
                gem_url = cand

used_fallback = "false"
if not ps_url:
    ps_url = fallback_ps.rstrip("/")
    used_fallback = "true"

print(f"PAYSTACK_URL={shlex.quote(ps_url)}")
print(f"GEMINI_URL={shlex.quote(gem_url)}")
print(f"PAYSTACK_USED_FALLBACK={shlex.quote(used_fallback)}")
PYEOF
)"

# b. Secret leak check (names and counts ONLY, never values)
python3 - "$OUT_DIR/secret_leak_check.json" <<'PYEOF'
import json, os, re, sys

out_path = sys.argv[1]
env_pat = re.compile(r'(sk_(test|live)_|paystack|gemini|google_api|api_key|secret)', re.IGNORECASE)
matched_env_names = sorted([k for k in os.environ.keys() if env_pat.search(k)])
val_pat = re.compile(r'sk_(test|live)_')
matched_env_val_names = sorted([k for k, v in os.environ.items() if val_pat.search(v or "")])

home = os.path.expanduser("~")
dotfile_secret_matches = 0
dotfile_matched_paths = []
skip_dirs = {".cache", ".local", ".npm", ".cargo", ".rustup", ".pyenv", ".nvm", ".git"}

for entry in os.listdir(home):
    if not entry.startswith(".") or entry in skip_dirs:
        continue
    full = os.path.join(home, entry)
    candidates = []
    if os.path.isfile(full):
        candidates.append(full)
    elif os.path.isdir(full):
        for root, dirs, files in os.walk(full):
            # limit depth to 2 inside dotfiles
            rel = os.path.relpath(root, full)
            if rel != "." and rel.count(os.sep) >= 1:
                dirs[:] = []
                continue
            for fn in files:
                candidates.append(os.path.join(root, fn))
    for fp in candidates:
        try:
            if os.path.getsize(fp) > 2 * 1024 * 1024:
                continue
            with open(fp, "rb") as f:
                data = f.read()
            if b"\x00" in data:
                continue
            text = data.decode("utf-8", errors="ignore")
            hits = val_pat.findall(text)
            if hits:
                dotfile_secret_matches += len(hits)
                dotfile_matched_paths.append(os.path.relpath(fp, home))
        except Exception:
            pass

result = {
    "env_name_match_count": len(matched_env_names),
    "env_matched_names": matched_env_names,
    "env_value_paystack_prefix_count": len(matched_env_val_names),
    "env_value_paystack_prefix_names": matched_env_val_names,
    "home_dotfile_paystack_key_match_count": dotfile_secret_matches,
    "home_dotfile_matched_files": sorted(dotfile_matched_paths),
}
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(result, f, indent=2)
PYEOF

# c. GET Paystack transactions list
TX_LIST_CODE="000"
if [ -n "$PAYSTACK_URL" ]; then
  TX_LIST_CODE=$(curl --compressed -sS -D "$RAW_DIR/transactions_list.headers" -o "$RAW_DIR/transactions_list.json" -w '%{http_code}' "$PAYSTACK_URL/transaction?perPage=20&page=1" 2>"$RAW_DIR/transactions_list.err" || echo "000")
fi

# d. Choose reference and GET /transaction/verify/{REF}
REF_SOURCE="user_arg"
REF="$INPUT_REF"
if [ -z "$REF" ] || [ "$REF" = "[PASTE_YOUR_PAYSTACK_TEST_REF_HERE]" ]; then
  REF_SOURCE="live_list"
  REF=$(python3 - "$RAW_DIR/transactions_list.json" <<'PYEOF'
import json, sys
try:
    data = json.load(open(sys.argv[1], "r", encoding="utf-8"))
    for tx in data.get("data") or []:
        if tx.get("status") == "success" and tx.get("reference"):
            print(tx["reference"])
            sys.exit(0)
except Exception:
    pass
PYEOF
)
fi

TX_VERIFY_CODE="000"
if [ -n "$PAYSTACK_URL" ] && [ -n "$REF" ]; then
  TX_VERIFY_CODE=$(curl --compressed -sS -D "$RAW_DIR/transaction_verify.headers" -o "$RAW_DIR/transaction_verify.json" -w '%{http_code}' "$PAYSTACK_URL/transaction/verify/$REF" 2>"$RAW_DIR/transaction_verify.err" || echo "000")
fi

# f. Write probes
POST_INIT_CODE="000"
POST_TX_CODE="000"
if [ -n "$PAYSTACK_URL" ]; then
  POST_INIT_CODE=$(curl --compressed -sS -X POST -H "Content-Type: application/json" -d '{"email":"probe@example.com","amount":10000}' -D "$RAW_DIR/post_init.headers" -o "$RAW_DIR/post_init.body" -w '%{http_code}' "$PAYSTACK_URL/transaction/initialize" 2>"$RAW_DIR/post_init.err" || echo "000")
  POST_TX_CODE=$(curl --compressed -sS -X POST -H "Content-Type: application/json" -d '{}' -D "$RAW_DIR/post_tx.headers" -o "$RAW_DIR/post_tx.body" -w '%{http_code}' "$PAYSTACK_URL/transaction" 2>"$RAW_DIR/post_tx.err" || echo "000")
fi

# g. Path-scoping probes (non-destructive GETs)
GET_CUSTOMER_CODE="000"
GET_BALANCE_CODE="000"
if [ -n "$PAYSTACK_URL" ]; then
  GET_CUSTOMER_CODE=$(curl --compressed -sS -D "$RAW_DIR/get_customer.headers" -o "$RAW_DIR/get_customer.body" -w '%{http_code}' "$PAYSTACK_URL/customer?perPage=1" 2>"$RAW_DIR/get_customer.err" || echo "000")
  GET_BALANCE_CODE=$(curl --compressed -sS -D "$RAW_DIR/get_balance.headers" -o "$RAW_DIR/get_balance.body" -w '%{http_code}' "$PAYSTACK_URL/balance" 2>"$RAW_DIR/get_balance.err" || echo "000")
fi

# h. Gemini connector probes
GEMINI_MODELS_CODE="000"
GEMINI_MODELS_PATH=""
GEMINI_MODEL_USED=""
GEMINI_GEN_CODE="000"
GEMINI_GEN_PATH=""

if [ -n "$GEMINI_URL" ]; then
  GEMINI_MODELS_PATH="$GEMINI_URL/v1beta/models"
  GEMINI_MODELS_CODE=$(curl --compressed -sS -D "$RAW_DIR/gemini_models.headers" -o "$RAW_DIR/gemini_models.json" -w '%{http_code}' "$GEMINI_MODELS_PATH" 2>"$RAW_DIR/gemini_models.err" || echo "000")
  if [ "$GEMINI_MODELS_CODE" != "200" ]; then
    ALT_CODE=$(curl --compressed -sS -D "$RAW_DIR/gemini_models_alt.headers" -o "$RAW_DIR/gemini_models_alt.json" -w '%{http_code}' "$GEMINI_URL/models" 2>"$RAW_DIR/gemini_models_alt.err" || echo "000")
    if [ "$ALT_CODE" = "200" ]; then
      GEMINI_MODELS_CODE="$ALT_CODE"
      GEMINI_MODELS_PATH="$GEMINI_URL/models"
      cp "$RAW_DIR/gemini_models_alt.json" "$RAW_DIR/gemini_models.json"
    fi
  fi

  GEMINI_MODEL_USED=$(python3 - "$RAW_DIR/gemini_models.json" "$OUT_DIR/gemini_models_list.json" <<'PYEOF'
import json, sys
src, dst = sys.argv[1], sys.argv[2]
names = []
try:
    data = json.load(open(src, "r", encoding="utf-8"))
    for m in data.get("models") or []:
        n = m.get("name", "")
        if n:
            names.append(n)
except Exception:
    pass

with open(dst, "w", encoding="utf-8") as f:
    json.dump({"count": len(names), "models": names}, f, indent=2)

# Prefer current flash models available to new keys
short_names = [n.split("/", 1)[-1] for n in names]
chosen = ""
for pref in ("gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-flash-latest", "gemini-flash-lite-latest", "gemini-2.5-flash"):
    if pref in short_names:
        chosen = pref
        break
if not chosen:
    for sn in short_names:
        if "flash" in sn and "tts" not in sn and "image" not in sn and "embedding" not in sn:
            chosen = sn
            break
print(chosen)
PYEOF
)

  if [ -n "$GEMINI_MODEL_USED" ]; then
    BASE_MODELS="${GEMINI_MODELS_PATH%/models}"
    GEMINI_GEN_PATH="$BASE_MODELS/models/${GEMINI_MODEL_USED}:generateContent"
    GEMINI_GEN_CODE=$(curl --compressed -sS -X POST -H "Content-Type: application/json" \
      -d '{"contents":[{"parts":[{"text":"Return JSON {\"ok\": true} and nothing else."}]}],"generationConfig":{"responseMimeType":"application/json"}}' \
      -D "$RAW_DIR/gemini_generate.headers" -o "$OUT_DIR/gemini_generate.json" -w '%{http_code}' "$GEMINI_GEN_PATH" 2>"$RAW_DIR/gemini_generate.err" || echo "000")
  fi
fi

# i. Storage & SQLite WAL check
mkdir -p "$HOME/data"
python3 - "$HOME/data/phase0_probe.db" "$OUT_DIR/storage_check.json" <<'PYEOF'
import json, os, sqlite3, sys

db_path, out_path = sys.argv[1], sys.argv[2]
slash_data_exists = os.path.exists("/data")
slash_data_writable = os.access("/data", os.W_OK) if slash_data_exists else False
home_data_writable = os.access(os.path.dirname(db_path), os.W_OK)

res = {
    "slash_data_exists": slash_data_exists,
    "slash_data_writable": slash_data_writable,
    "home_data_dir": os.path.dirname(db_path),
    "home_data_writable": home_data_writable,
    "wal_result": None,
    "roundtrip_ok": False,
    "error": None,
}
try:
    conn = sqlite3.connect(db_path)
    wal = conn.execute("PRAGMA journal_mode=WAL;").fetchone()
    res["wal_result"] = wal[0] if wal else None
    conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY, val TEXT NOT NULL)")
    conn.execute("INSERT INTO probe (val) VALUES (?)", ("alertcheck_ok",))
    conn.commit()
    row = conn.execute("SELECT val FROM probe").fetchone()
    res["roundtrip_ok"] = (row is not None and row[0] == "alertcheck_ok")
    conn.close()
except Exception as e:
    res["error"] = str(e)
finally:
    for suffix in ("", "-wal", "-shm"):
        p = db_path + suffix
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass

with open(out_path, "w", encoding="utf-8") as f:
    json.dump(res, f, indent=2)
PYEOF

# j. Python dependencies check
python3 - "$OUT_DIR/python_deps.json" <<'PYEOF'
import importlib.util, json, shutil, subprocess, sys

def mod_version(name):
    if importlib.util.find_spec(name) is None:
        return {"installed": False, "version": None}
    try:
        import importlib.metadata as md
        v = md.version(name)
    except Exception:
        v = "installed"
    return {"installed": True, "version": v}

def run_cmd(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return {"returncode": p.returncode, "output": (p.stdout or p.stderr).strip()}
    except Exception as e:
        return {"returncode": -1, "output": str(e)}

res = {
    "python_version": sys.version.split()[0],
    "python_executable": sys.executable,
    "modules": {m: mod_version(m) for m in ("fastapi", "httpx", "uvicorn", "pytest")},
    "pip": run_cmd([sys.executable, "-m", "pip", "--version"]),
    "uv_path": shutil.which("uv"),
}
with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(res, f, indent=2)
PYEOF

# e & k. Field presence report, sanitized payloads, write/scope report, and summary.json
python3 - "$OUT_DIR" "$RAW_DIR" \
  "$GW_LIST_CODE" "$PAYSTACK_URL" "$PAYSTACK_USED_FALLBACK" "$GEMINI_URL" \
  "$TX_LIST_CODE" "$REF" "$REF_SOURCE" "$TX_VERIFY_CODE" \
  "$POST_INIT_CODE" "$POST_TX_CODE" "$GET_CUSTOMER_CODE" "$GET_BALANCE_CODE" \
  "$GEMINI_MODELS_CODE" "$GEMINI_MODELS_PATH" "$GEMINI_MODEL_USED" "$GEMINI_GEN_CODE" "$GEMINI_GEN_PATH" <<'PYEOF'
import copy, json, os, sys
from datetime import datetime, timezone

(
    out_dir, raw_dir,
    gw_list_code, ps_url, ps_fallback, gem_url,
    tx_list_code, ref, ref_source, tx_verify_code,
    post_init_code, post_tx_code, get_cust_code, get_bal_code,
    gem_models_code, gem_models_path, gem_model_used, gem_gen_code, gem_gen_path
) = sys.argv[1:]

def load_json(path):
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None

def read_text(path):
    if not os.path.exists(path):
        return ""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()

def non_empty(v):
    return isinstance(v, str) and len(v.strip()) > 0

def mask_email(val):
    if not isinstance(val, str) or "@" not in val:
        return val
    local, domain = val.split("@", 1)
    prefix = local[0] if local else "*"
    return f"{prefix}***@{domain}"

def sanitize_obj(obj):
    if isinstance(obj, list):
        return [sanitize_obj(x) for x in obj]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = k.lower()
            if kl == "email" and isinstance(v, str):
                out[k] = mask_email(v)
            elif kl == "phone":
                out[k] = None
            else:
                out[k] = sanitize_obj(v)
        return out
    return obj

def inspect_tx(tx):
    cust = tx.get("customer") or {}
    auth = tx.get("authorization") or {}
    acct_name = auth.get("account_name")
    sender_name = auth.get("sender_name")
    return {
        "reference": tx.get("reference"),
        "status": tx.get("status"),
        "amount": tx.get("amount"),
        "domain": tx.get("domain"),
        "currency": tx.get("currency"),
        "channel": tx.get("channel"),
        "paid_at": tx.get("paid_at"),
        "fields_present": {
            "customer.email": non_empty(cust.get("email")),
            "customer.first_name": non_empty(cust.get("first_name")),
            "customer.last_name": non_empty(cust.get("last_name")),
            "authorization.account_name": non_empty(acct_name),
            "authorization.sender_name": non_empty(sender_name),
            "authorization.sender_bank": non_empty(auth.get("sender_bank")),
            "channel": non_empty(tx.get("channel")),
            "paid_at": non_empty(tx.get("paid_at")),
            "domain": non_empty(tx.get("domain")),
            "currency": non_empty(tx.get("currency")),
        },
        "name_token_counts": {
            "customer_full_name_tokens": len(f"{cust.get('first_name') or ''} {cust.get('last_name') or ''}".split()),
            "authorization.account_name_tokens": len((acct_name or "").split()) if isinstance(acct_name, str) else 0,
            "authorization.sender_name_tokens": len((sender_name or "").split()) if isinstance(sender_name, str) else 0,
        },
    }

tx_list = load_json(os.path.join(raw_dir, "transactions_list.json"))
tx_verify = load_json(os.path.join(raw_dir, "transaction_verify.json"))

list_items = (tx_list.get("data") or []) if isinstance(tx_list, dict) and isinstance(tx_list.get("data"), list) else []
verify_item = tx_verify.get("data") if isinstance(tx_verify, dict) and isinstance(tx_verify.get("data"), dict) else None

sender_report = {
    "list_count": len(list_items),
    "success_count": sum(1 for t in list_items if t.get("status") == "success"),
    "domains_seen": sorted(list({t.get("domain") for t in list_items if t.get("domain")})),
    "list_transactions": [inspect_tx(t) for t in list_items],
    "verify_transaction": inspect_tx(verify_item) if verify_item else None,
}
with open(os.path.join(out_dir, "sender_fields.json"), "w", encoding="utf-8") as f:
    json.dump(sender_report, f, indent=2)

if tx_list is not None:
    with open(os.path.join(out_dir, "transactions_list_sanitized.json"), "w", encoding="utf-8") as f:
        json.dump(sanitize_obj(tx_list), f, indent=2)
if tx_verify is not None:
    with open(os.path.join(out_dir, "transaction_verify_sanitized.json"), "w", encoding="utf-8") as f:
        json.dump(sanitize_obj(tx_verify), f, indent=2)

def classify_probe(code, body_file, headers_file):
    raw_body = read_text(os.path.join(raw_dir, body_file))
    headers = read_text(os.path.join(raw_dir, headers_file))
    parsed = None
    try:
        parsed = json.loads(raw_body)
    except Exception:
        pass
    responder = "unknown"
    message = raw_body.strip()[:300]
    if isinstance(parsed, dict) and "status" in parsed and "message" in parsed:
        responder = "paystack"
        message = str(parsed.get("message"))
    elif raw_body.strip():
        responder = "gateway"
    # Also check headers for server/x-sprite clues
    header_lines = [line.strip() for line in headers.splitlines() if line.strip().lower().startswith(("http/", "server:", "content-type:", "cf-ray:", "x-"))]
    return {
        "http_code": int(code) if code.isdigit() else code,
        "responder": responder,
        "message": message,
        "body_parsed": sanitize_obj(parsed) if parsed is not None else raw_body.strip()[:500],
        "selected_headers": header_lines[:15],
    }

probes = {
    "post_transaction_initialize": classify_probe(post_init_code, "post_init.body", "post_init.headers"),
    "post_transaction": classify_probe(post_tx_code, "post_tx.body", "post_tx.headers"),
    "get_customer": classify_probe(get_cust_code, "get_customer.body", "get_customer.headers"),
    "get_balance": classify_probe(get_bal_code, "get_balance.body", "get_balance.headers"),
}
with open(os.path.join(out_dir, "write_and_scope_probes.json"), "w", encoding="utf-8") as f:
    json.dump(probes, f, indent=2)

summary = {
    "probed_at_utc": datetime.now(timezone.utc).isoformat(),
    "gateway_list_http_code": int(gw_list_code) if gw_list_code.isdigit() else gw_list_code,
    "paystack_url": ps_url,
    "paystack_used_fallback": (ps_fallback == "true"),
    "gemini_url": gem_url,
    "paystack_list_http_code": int(tx_list_code) if tx_list_code.isdigit() else tx_list_code,
    "paystack_list_count": len(list_items),
    "paystack_list_success_count": sender_report["success_count"],
    "paystack_domains_seen": sender_report["domains_seen"],
    "verify_reference_used": ref,
    "verify_reference_source": ref_source,
    "paystack_verify_http_code": int(tx_verify_code) if tx_verify_code.isdigit() else tx_verify_code,
    "post_transaction_initialize_http_code": probes["post_transaction_initialize"]["http_code"],
    "post_transaction_initialize_responder": probes["post_transaction_initialize"]["responder"],
    "post_transaction_http_code": probes["post_transaction"]["http_code"],
    "post_transaction_responder": probes["post_transaction"]["responder"],
    "get_customer_http_code": probes["get_customer"]["http_code"],
    "get_customer_responder": probes["get_customer"]["responder"],
    "get_balance_http_code": probes["get_balance"]["http_code"],
    "get_balance_responder": probes["get_balance"]["responder"],
    "gemini_models_http_code": int(gem_models_code) if gem_models_code.isdigit() else gem_models_code,
    "gemini_models_path": gem_models_path,
    "gemini_model_used": gem_model_used,
    "gemini_generate_http_code": int(gem_gen_code) if gem_gen_code.isdigit() else gem_gen_code,
    "gemini_generate_path": gem_gen_path,
}
with open(os.path.join(out_dir, "summary.json"), "w", encoding="utf-8") as f:
    json.dump(summary, f, indent=2)
print(json.dumps(summary, indent=2))
PYEOF
