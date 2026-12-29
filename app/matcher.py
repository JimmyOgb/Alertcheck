"""Strict 4-state deterministic payment verification matcher (only Python decides PAID)."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from app import ledger
from app.config import Settings
from app.money import kobo_to_ngn_str, parse_ngn_to_kobo
from app.paystack import REF_RE

_HONORIFICS = {"mr", "mrs", "miss", "ms", "dr", "chief", "alhaji", "engr"}
_ALPHA_RE = re.compile(r"[a-z]+")
_ALLOWED_NGN_STRINGS = {"", "ngn", "₦", "naira"}


def parse_paid_at(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def in_window(paid_at: datetime | None, now: datetime, window_minutes: int) -> bool:
    if paid_at is None:
        return False
    now_utc = now.astimezone(timezone.utc)
    return (now_utc - timedelta(minutes=window_minutes)) <= paid_at <= (now_utc + timedelta(minutes=5))


def norm_tokens(name: str | None) -> set[str]:
    if not name or not isinstance(name, str):
        return set()
    tokens = _ALPHA_RE.findall(name.lower())
    return {t for t in tokens if len(t) >= 2 and t not in _HONORIFICS}


def paystack_name_tokens(tx: dict[str, Any]) -> set[str]:
    cust = tx.get("customer") or {}
    auth = tx.get("authorization") or {}
    tokens: set[str] = set()
    full = f"{cust.get('first_name') or ''} {cust.get('last_name') or ''}".strip()
    tokens |= norm_tokens(full)
    tokens |= norm_tokens(auth.get("account_name"))
    tokens |= norm_tokens(auth.get("sender_name"))
    return tokens


def mask_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    local, domain = email.strip().split("@", 1)
    prefix = local[0] if local else "*"
    return f"{prefix}***@{domain}"


def format_sender_display(tx: dict[str, Any]) -> str:
    cust = tx.get("customer") or {}
    auth = tx.get("authorization") or {}
    name = f"{cust.get('first_name') or ''} {cust.get('last_name') or ''}".strip()
    if not name:
        name = str(auth.get("account_name") or auth.get("sender_name") or "").strip()
    masked = mask_email(cust.get("email"))
    if name and masked:
        return f"{name} · {masked}"
    return name or masked or "Unknown payer"


def format_matched_tx(tx: dict[str, Any]) -> dict[str, Any]:
    return {
        "reference": tx.get("reference"),
        "amount_ngn": kobo_to_ngn_str(int(tx["amount"])),
        "paid_at": tx.get("paid_at"),
        "channel": tx.get("channel"),
        "sender_display": format_sender_display(tx),
        "domain": tx.get("domain") or "unknown",
    }


def format_prior_claim(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "sale_id": row["id"],
        "reference": row["paystack_reference"],
        "claimed_at": row["claimed_at"],
        "amount_ngn": kobo_to_ngn_str(int(row["amount_kobo"])),
    }


def _email_match(supplied_email: str, tx: dict[str, Any]) -> bool:
    tx_email = ((tx.get("customer") or {}).get("email") or "").strip().lower()
    return bool(tx_email) and supplied_email.strip().lower() == tx_email


def _full_name_match(supplied_name: str, tx: dict[str, Any]) -> bool:
    sup = norm_tokens(supplied_name)
    if len(sup) < 2:
        return False
    ps_tokens = paystack_name_tokens(tx)
    return len(sup & ps_tokens) >= 2


def _contradicts(tx: dict[str, Any], emails: list[str], names: list[str]) -> bool:
    tx_email = ((tx.get("customer") or {}).get("email") or "").strip().lower()
    for em in emails:
        if tx_email and em.strip().lower() != tx_email:
            return True

    ps_tokens = paystack_name_tokens(tx)
    if ps_tokens:
        for nm in names:
            sup = norm_tokens(nm)
            if len(sup) >= 1 and len(sup & ps_tokens) == 0:
                return True
    return False


def _matches_any_id(tx: dict[str, Any], emails: list[str], names: list[str]) -> str | None:
    for em in emails:
        if _email_match(em, tx):
            return "email"
    for nm in names:
        if _full_name_match(nm, tx):
            return "full_name"
    return None


def _check_global_contradiction(extracted: dict[str, Any], expected_kobo: int) -> str | None:
    claimed_amt = extracted.get("claimed_amount_ngn")
    if claimed_amt:
        try:
            claimed_kobo = parse_ngn_to_kobo(str(claimed_amt))
            if claimed_kobo != expected_kobo:
                return (
                    f"Alert claims ₦{kobo_to_ngn_str(claimed_kobo)}, which contradicts "
                    f"expected sale amount ₦{kobo_to_ngn_str(expected_kobo)}."
                )
        except ValueError:
            pass

    currency = (extracted.get("currency") or "").strip().lower()
    if currency and currency not in _ALLOWED_NGN_STRINGS:
        return f"Alert currency {extracted.get('currency')!r} contradicts expected NGN sale."

    return None


def _build_response(
    *,
    verdict: str,
    reason: str,
    question: str | None,
    matched_transaction: dict[str, Any] | None,
    prior_claim: dict[str, Any] | None,
    extracted: dict[str, Any],
    parser_mode: str,
    paystack_domain: str,
    require_reference_mode: bool,
    matched_by: str | None = None,
) -> dict[str, Any]:
    resp = {
        "verdict": verdict,
        "reason": reason,
        "question": question,
        "question_source": "template" if question else None,
        "matched_transaction": matched_transaction,
        "prior_claim": prior_claim,
        "extracted_fields": extracted,
        "parser_mode": parser_mode,
        "prompt_injection_detected": bool(extracted.get("prompt_injection_detected")),
        "paystack_domain": paystack_domain,
        "require_reference_mode": require_reference_mode,
    }
    if matched_by:
        resp["matched_by"] = matched_by
    return resp


def _run_path_a(
    *,
    ref: str,
    expected_kobo: int,
    window_minutes: int,
    emails: list[str],
    names: list[str],
    global_contradiction: str | None,
    extracted: dict[str, Any],
    parser_mode: str,
    paystack: Any,
    ledger_conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    allow_404_fallthrough: bool,
) -> dict[str, Any] | None:
    if not REF_RE.match(ref):
        if allow_404_fallthrough:
            return None
        return _build_response(
            verdict="NOT PAID",
            reason="Invalid Paystack reference format.",
            question=None,
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=paystack.current_domain(),
            require_reference_mode=settings.require_reference_for_paid,
        )

    # 1. Ledger already has ref -> ALREADY USED
    existing = ledger.get_claim(ledger_conn, ref)
    if existing is not None:
        return _build_response(
            verdict="ALREADY USED",
            reason=f"Reference {ref} was already claimed on {existing['claimed_at']}.",
            question=None,
            matched_transaction=None,
            prior_claim=format_prior_claim(existing),
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=existing.get("paystack_domain") or paystack.current_domain(),
            require_reference_mode=settings.require_reference_for_paid,
        )

    # 2. Paystack verify
    status_code, payload = paystack.verify(ref)
    if status_code == 404 or not payload or payload.get("status") is not True or not isinstance(payload.get("data"), dict):
        if allow_404_fallthrough:
            return None
        return _build_response(
            verdict="NOT PAID",
            reason="Paystack has no transaction with this reference.",
            question=None,
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=paystack.current_domain(),
            require_reference_mode=settings.require_reference_for_paid,
        )

    tx = payload["data"]
    domain = str(tx.get("domain") or paystack.current_domain() or "unknown").lower()

    # 3. data.status != "success"
    tx_status = str(tx.get("status") or "unknown")
    if tx_status != "success":
        return _build_response(
            verdict="NOT PAID",
            reason=f"Paystack transaction status is '{tx_status}', not 'success'.",
            question=None,
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
        )

    # 4. Exact kobo amount check
    tx_amount = tx.get("amount")
    if not isinstance(tx_amount, int) or isinstance(tx_amount, bool) or tx_amount != expected_kobo:
        actual_str = kobo_to_ngn_str(tx_amount) if isinstance(tx_amount, int) and not isinstance(tx_amount, bool) else str(tx_amount)
        return _build_response(
            verdict="NOT PAID",
            reason=f"Paystack amount ₦{actual_str} ≠ expected ₦{kobo_to_ngn_str(expected_kobo)}.",
            question=None,
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
        )

    # 5. Currency check
    tx_currency = str(tx.get("currency") or "").upper()
    if tx_currency != "NGN":
        return _build_response(
            verdict="NOT PAID",
            reason=f"Paystack transaction currency is '{tx_currency}', expected 'NGN'.",
            question=None,
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
        )

    # 6. Contradiction check
    if global_contradiction:
        return _build_response(
            verdict="NOT CONFIRMED",
            reason=global_contradiction,
            question="The customer alert conflicts with the expected sale amount/currency. Confirm the exact Paystack receipt with the customer.",
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
        )

    if _contradicts(tx, emails, names):
        return _build_response(
            verdict="NOT CONFIRMED",
            reason="Supplied payer name/email contradicts the Paystack record for this reference.",
            question="The payer details in the alert do not match this Paystack reference. Confirm the customer's checkout email or escalate to the shop owner.",
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
        )

    # 7. Freshness window check
    paid_at = parse_paid_at(tx.get("paid_at"))
    if not in_window(paid_at, now, window_minutes):
        return _build_response(
            verdict="NOT CONFIRMED",
            reason="Valid unclaimed payment found, but it is older than the shift window — escalate to shop owner.",
            question="This payment is outside the selected shift window. Escalate to the shop owner or widen the window if authorized.",
            matched_transaction=format_matched_tx(tx),
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
        )

    # 8. Atomic claim
    canonical_ref = str(tx.get("reference") or ref)
    outcome, row = ledger.claim(
        ledger_conn,
        paystack_reference=canonical_ref,
        amount_kobo=expected_kobo,
        currency="NGN",
        paystack_paid_at=str(tx.get("paid_at") or ""),
        channel=tx.get("channel"),
        sender_display=format_sender_display(tx),
        paystack_domain=domain,
        matched_by="reference",
        claimed_at=ledger.utc_now_iso(now),
    )
    if outcome == "already":
        return _build_response(
            verdict="ALREADY USED",
            reason=f"Reference {canonical_ref} was already claimed on {row['claimed_at']}.",
            question=None,
            matched_transaction=None,
            prior_claim=format_prior_claim(row),
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=row.get("paystack_domain") or domain,
            require_reference_mode=settings.require_reference_for_paid,
        )

    return _build_response(
        verdict="PAID",
        reason=f"Verified by Paystack reference {canonical_ref} for ₦{kobo_to_ngn_str(expected_kobo)}.",
        question=None,
        matched_transaction=format_matched_tx(tx),
        prior_claim=None,
        extracted=extracted,
        parser_mode=parser_mode,
        paystack_domain=domain,
        require_reference_mode=settings.require_reference_for_paid,
        matched_by="reference",
    )


def decide(
    *,
    expected_kobo: int,
    window_minutes: int,
    manual_reference: str,
    extracted: dict[str, Any],
    parser_mode: str,
    hint: dict[str, str | None],
    paystack: Any,
    ledger_conn: sqlite3.Connection,
    settings: Settings,
    now: datetime | None = None,
) -> dict[str, Any]:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    emails = [e for e in (extracted.get("sender_email"), hint.get("email")) if e]
    names = [n for n in (extracted.get("sender_name"), hint.get("name")) if n]
    global_contradiction = _check_global_contradiction(extracted, expected_kobo)

    # Explicit reference: manual_reference or hint.reference
    explicit_ref = (manual_reference or "").strip() or (hint.get("reference") or "").strip()
    if explicit_ref:
        result = _run_path_a(
            ref=explicit_ref,
            expected_kobo=expected_kobo,
            window_minutes=window_minutes,
            emails=emails,
            names=names,
            global_contradiction=global_contradiction,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack=paystack,
            ledger_conn=ledger_conn,
            settings=settings,
            now=now_utc,
            allow_404_fallthrough=False,
        )
        assert result is not None
        return result

    # Extracted-only possible_reference: try Path A, fall through to Path B on 404
    extracted_ref = (extracted.get("possible_reference") or "").strip()
    if extracted_ref and REF_RE.match(extracted_ref):
        result = _run_path_a(
            ref=extracted_ref,
            expected_kobo=expected_kobo,
            window_minutes=window_minutes,
            emails=emails,
            names=names,
            global_contradiction=global_contradiction,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack=paystack,
            ledger_conn=ledger_conn,
            settings=settings,
            now=now_utc,
            allow_404_fallthrough=True,
        )
        if result is not None:
            return result

    # Path B: Forwarded customer alert without reference
    if settings.require_reference_for_paid:
        return _build_response(
            verdict="NOT CONFIRMED",
            reason="Paystack reference is required to confirm payment.",
            question="Ask the customer for the Paystack payment reference (starts with T…) and enter it below.",
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=paystack.current_domain(),
            require_reference_mode=True,
        )

    # Fetch up to 3 pages of 50 transactions while oldest returned item is still within window
    all_txs: list[dict[str, Any]] = []
    cutoff = now_utc - timedelta(minutes=window_minutes)
    for page in range(1, 4):
        batch = paystack.list_transactions(page=page, per_page=50)
        if not batch:
            break
        all_txs.extend(batch)
        if len(batch) < 50:
            break
        oldest_dt = parse_paid_at(batch[-1].get("paid_at") or batch[-1].get("created_at"))
        if oldest_dt is None or oldest_dt < cutoff:
            break

    domain = "unknown"
    for t in all_txs:
        d = str(t.get("domain") or "").strip().lower()
        if d in ("test", "live"):
            domain = d
            break
    if domain == "unknown":
        domain = paystack.current_domain()

    candidates = [
        tx
        for tx in all_txs
        if tx.get("status") == "success"
        and isinstance(tx.get("amount"), int)
        and not isinstance(tx.get("amount"), bool)
        and tx.get("amount") == expected_kobo
        and str(tx.get("currency") or "").upper() == "NGN"
        and in_window(parse_paid_at(tx.get("paid_at")), now_utc, window_minutes)
        and tx.get("reference")
    ]

    refs = {str(tx["reference"]) for tx in candidates}
    claimed_map = ledger.claimed_refs(ledger_conn, refs)
    unused = [tx for tx in candidates if str(tx["reference"]) not in claimed_map]
    used = [tx for tx in candidates if str(tx["reference"]) in claimed_map]

    if global_contradiction:
        return _build_response(
            verdict="NOT CONFIRMED",
            reason=global_contradiction,
            question="The alert amount or currency does not match the expected sale. Ask the customer for the exact Paystack reference.",
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=False,
        )

    ident_unused: list[tuple[dict[str, Any], str]] = []
    for tx in unused:
        if _contradicts(tx, emails, names):
            continue
        how = _matches_any_id(tx, emails, names)
        if how:
            ident_unused.append((tx, how))

    ident_used: list[dict[str, Any]] = []
    for tx in used:
        if _contradicts(tx, emails, names):
            continue
        if _matches_any_id(tx, emails, names):
            ident_used.append(tx)

    # Exactly 1 unused identifier-verified match -> claim -> PAID
    if len(ident_unused) == 1:
        tx, matched_by = ident_unused[0]
        ref = str(tx["reference"])
        tx_dom = str(tx.get("domain") or domain or "unknown").lower()
        outcome, row = ledger.claim(
            ledger_conn,
            paystack_reference=ref,
            amount_kobo=expected_kobo,
            currency="NGN",
            paystack_paid_at=str(tx.get("paid_at") or ""),
            channel=tx.get("channel"),
            sender_display=format_sender_display(tx),
            paystack_domain=tx_dom,
            matched_by=matched_by,
            claimed_at=ledger.utc_now_iso(now_utc),
        )
        if outcome == "already":
            return _build_response(
                verdict="ALREADY USED",
                reason=f"Reference {ref} was already claimed on {row['claimed_at']}.",
                question=None,
                matched_transaction=None,
                prior_claim=format_prior_claim(row),
                extracted=extracted,
                parser_mode=parser_mode,
                paystack_domain=row.get("paystack_domain") or tx_dom,
                require_reference_mode=False,
            )
        return _build_response(
            verdict="PAID",
            reason=f"Verified unique unclaimed ₦{kobo_to_ngn_str(expected_kobo)} payment ({ref}) matched by {matched_by}.",
            question=None,
            matched_transaction=format_matched_tx(tx),
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=tx_dom,
            require_reference_mode=False,
            matched_by=matched_by,
        )

    # 2+ unused matches -> ambiguous
    if len(ident_unused) >= 2:
        return _build_response(
            verdict="NOT CONFIRMED",
            reason="Two or more unclaimed payments match these details.",
            question="Two or more payments match — ask the customer for the Paystack reference.",
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=False,
        )

    # 0 unused matches, but already-used match matches payer identifier -> ALREADY USED
    if len(unused) == 0 and len(ident_used) >= 1:
        used_ref = str(ident_used[0]["reference"])
        prior_row = claimed_map[used_ref]
        return _build_response(
            verdict="ALREADY USED",
            reason=f"Matching payment {used_ref} was already claimed on {prior_row['claimed_at']}.",
            question=None,
            matched_transaction=None,
            prior_claim=format_prior_claim(prior_row),
            extracted=extracted,
            parser_mode=parser_mode,
            paystack_domain=prior_row.get("paystack_domain") or domain,
            require_reference_mode=False,
        )

    # Otherwise NOT CONFIRMED with targeted deterministic question
    amt_str = kobo_to_ngn_str(expected_kobo)
    if len(unused) == 0:
        reason = f"No unclaimed successful ₦{amt_str} payment found in the last {window_minutes} minutes."
        question = (
            f"No successful ₦{amt_str} payment in the last {window_minutes} min. "
            "Ask the customer for the Paystack reference (starts with T…) or wait 1 minute and re-check."
        )
    elif not emails and not names:
        reason = (
            f"Found {len(unused)} unclaimed ₦{amt_str} payment(s), but amount and time alone never confirm PAID."
        )
        question = "Ask the customer for the email they used at Paystack checkout, or their full name."
    elif any(_contradicts(tx, emails, names) for tx in unused):
        reason = "Supplied payer name/email contradicts the unclaimed Paystack payment(s) in this window."
        question = (
            f"The name/email given doesn't match the ₦{amt_str} payment(s) Paystack received. "
            "Ask for the Paystack reference."
        )
    else:
        reason = "Payer identifier is incomplete (full first + last name or checkout email required)."
        question = "Ask the customer for the email they used at Paystack checkout, or their full name (first and last)."

    return _build_response(
        verdict="NOT CONFIRMED",
        reason=reason,
        question=question,
        matched_transaction=None,
        prior_claim=None,
        extracted=extracted,
        parser_mode=parser_mode,
        paystack_domain=domain,
        require_reference_mode=False,
    )
