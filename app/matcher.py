"""Strict 4-state deterministic payment verification matcher (only Python decides PAID)."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from app import ledger
from app.config import Settings
from app.extractor import norm_name_tokens
from app.money import kobo_to_ngn_str, parse_ngn_to_kobo
from app.paystack import REF_RE

_ALLOWED_NGN_STRINGS = {"", "ngn", "₦", "naira"}
_MAX_ENRICH_CANDIDATES = 5
_MAX_NO_REF_WINDOW_MINUTES = 60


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
    return norm_name_tokens(name)


def paystack_name_tokens(tx: dict[str, Any]) -> set[str]:
    cust = tx.get("customer") or {}
    auth = tx.get("authorization") or {}
    tokens: set[str] = set()
    full = f"{cust.get('first_name') or ''} {cust.get('last_name') or ''}".strip()
    tokens |= norm_tokens(full)
    tokens |= norm_tokens(auth.get("account_name"))
    if not (str(auth.get("sender_name") or "").strip().upper() == "TEST PAYER" and str(tx.get("domain") or "").strip().lower() == "test"):
        tokens |= norm_tokens(auth.get("sender_name"))
    return tokens


def tx_last3(tx: dict[str, Any]) -> str | None:
    auth = tx.get("authorization") or {}
    raw = auth.get("sender_bank_account_number")
    if not raw or not isinstance(raw, str):
        return None
    if raw.strip() == "XXXXXXX890" and str(tx.get("domain") or "").strip().lower() == "test":
        return None
    digits = re.sub(r"\D", "", raw)
    return digits[-3:] if len(digits) >= 3 else None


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


def _last3_match(supplied_last3: str, tx: dict[str, Any]) -> bool:
    tx_l3 = tx_last3(tx)
    return bool(tx_l3) and supplied_last3.strip() == tx_l3


def _contradicts(
    tx: dict[str, Any],
    emails: list[str],
    names: list[str],
    last3s: list[str],
) -> bool:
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

    tx_l3 = tx_last3(tx)
    if tx_l3:
        for l3 in last3s:
            if l3.strip() and l3.strip() != tx_l3:
                return True

    return False


def _matches_any_id(
    tx: dict[str, Any],
    emails: list[str],
    names: list[str],
    last3s: list[str],
) -> tuple[str, str] | None:
    for em in emails:
        if _email_match(em, tx):
            return "email", f"Matched by checkout email ({mask_email(em) or 'email'})"
    for l3 in last3s:
        if _last3_match(l3, tx):
            return "account_last3", f"Matched by account last 3 ({l3})"
    for nm in names:
        if _full_name_match(nm, tx):
            return "full_name", "Matched by payer full name"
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


def _checks(
    *,
    amount: tuple[str, str],
    window: tuple[str, str],
    ledger_chk: tuple[str, str],
    identity: tuple[str, str],
) -> dict[str, dict[str, str]]:
    return {
        "amount": {"status": amount[0], "detail": amount[1]},
        "window": {"status": window[0], "detail": window[1]},
        "ledger": {"status": ledger_chk[0], "detail": ledger_chk[1]},
        "identity": {"status": identity[0], "detail": identity[1]},
    }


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
    checks: dict[str, dict[str, str]],
    grounding_discards: list[str] | None = None,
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
        "grounding_discards": list(grounding_discards or []),
        "checks": checks,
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
    last3s: list[str],
    global_contradiction: str | None,
    extracted: dict[str, Any],
    grounding_discards: list[str],
    parser_mode: str,
    paystack: Any,
    ledger_conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    allow_404_fallthrough: bool,
) -> dict[str, Any] | None:
    expected_str = kobo_to_ngn_str(expected_kobo)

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
            grounding_discards=grounding_discards,
            parser_mode=parser_mode,
            paystack_domain=paystack.current_domain(),
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("pending", f"Expected ₦{expected_str}"),
                window=("pending", f"Window {window_minutes}m"),
                ledger_chk=("pending", "Not checked"),
                identity=("fail", "Invalid Paystack reference syntax"),
            ),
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
            grounding_discards=grounding_discards,
            parser_mode=parser_mode,
            paystack_domain=existing.get("paystack_domain") or paystack.current_domain(),
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("pending", f"Prior claim ₦{kobo_to_ngn_str(int(existing['amount_kobo']))}"),
                window=("pending", "Blocked before Paystack lookup"),
                ledger_chk=("fail", f"Already claimed (sale #{existing['id']})"),
                identity=("pass", f"Reference {ref}"),
            ),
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
            grounding_discards=grounding_discards,
            parser_mode=parser_mode,
            paystack_domain=paystack.current_domain(),
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("fail", "Transaction not found on Paystack"),
                window=("pending", f"Window {window_minutes}m"),
                ledger_chk=("pass", "Unused in ledger"),
                identity=("fail", f"Unknown reference {ref}"),
            ),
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
            grounding_discards=grounding_discards,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("fail", f"Paystack status is '{tx_status}'"),
                window=("pending", f"Window {window_minutes}m"),
                ledger_chk=("pass", "Unused in ledger"),
                identity=("pass", f"Reference {ref}"),
            ),
        )

    # 4. Exact kobo amount check
    tx_amount = tx.get("amount")
    if not isinstance(tx_amount, int) or isinstance(tx_amount, bool) or tx_amount != expected_kobo:
        actual_str = (
            kobo_to_ngn_str(tx_amount)
            if isinstance(tx_amount, int) and not isinstance(tx_amount, bool)
            else str(tx_amount)
        )
        return _build_response(
            verdict="NOT PAID",
            reason=f"Paystack amount ₦{actual_str} ≠ expected ₦{expected_str}.",
            question=None,
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            grounding_discards=grounding_discards,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("fail", f"Paystack ₦{actual_str} ≠ expected ₦{expected_str} (kobo {tx_amount} vs {expected_kobo})"),
                window=("pending", f"Window {window_minutes}m"),
                ledger_chk=("pass", "Unused in ledger"),
                identity=("pass", f"Reference {ref}"),
            ),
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
            grounding_discards=grounding_discards,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("fail", f"Currency '{tx_currency}' ≠ NGN"),
                window=("pending", f"Window {window_minutes}m"),
                ledger_chk=("pass", "Unused in ledger"),
                identity=("pass", f"Reference {ref}"),
            ),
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
            grounding_discards=grounding_discards,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("fail", global_contradiction),
                window=("pending", f"Window {window_minutes}m"),
                ledger_chk=("pass", "Unused in ledger"),
                identity=("fail", "Alert amount/currency contradicts sale"),
            ),
        )

    if _contradicts(tx, emails, names, last3s):
        return _build_response(
            verdict="NOT CONFIRMED",
            reason="Supplied payer details contradict the Paystack record for this reference.",
            question="The payer details in the alert do not match this Paystack reference. Confirm with the customer or escalate to the shop owner.",
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            grounding_discards=grounding_discards,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("pass", f"Exact ₦{expected_str} ({expected_kobo} kobo)"),
                window=("pending", f"Window {window_minutes}m"),
                ledger_chk=("pass", "Unused in ledger"),
                identity=("fail", "Payer details contradict Paystack record"),
            ),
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
            grounding_discards=grounding_discards,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("pass", f"Exact ₦{expected_str} ({expected_kobo} kobo)"),
                window=("fail", f"Paid at {tx.get('paid_at') or 'unknown'} (outside {window_minutes}m window)"),
                ledger_chk=("pass", "Unused in ledger"),
                identity=("pass", f"Reference {ref}"),
            ),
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
            grounding_discards=grounding_discards,
            parser_mode=parser_mode,
            paystack_domain=row.get("paystack_domain") or domain,
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("pass", f"Exact ₦{expected_str}"),
                window=("pass", f"Within {window_minutes}m window"),
                ledger_chk=("fail", f"Already claimed (sale #{row['id']})"),
                identity=("pass", f"Reference {canonical_ref}"),
            ),
        )

    return _build_response(
        verdict="PAID",
        reason=f"Verified by Paystack reference {canonical_ref} for ₦{expected_str}.",
        question=None,
        matched_transaction=format_matched_tx(tx),
        prior_claim=None,
        extracted=extracted,
        grounding_discards=grounding_discards,
        parser_mode=parser_mode,
        paystack_domain=domain,
        require_reference_mode=settings.require_reference_for_paid,
        checks=_checks(
            amount=("pass", f"Exact ₦{expected_str} ({expected_kobo} kobo)"),
            window=("pass", f"Within {window_minutes}m window"),
            ledger_chk=("pass", "Unused in ledger — claimed now"),
            identity=("pass", f"Verified by reference {canonical_ref}"),
        ),
        matched_by="reference",
    )


def _enrich_candidates(
    candidates: list[dict[str, Any]],
    expected_kobo: int,
    paystack: Any,
) -> list[dict[str, Any]]:
    sorted_cands = sorted(
        candidates,
        key=lambda t: parse_paid_at(t.get("paid_at")) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    enriched: list[dict[str, Any]] = []
    for idx, cand in enumerate(sorted_cands):
        copy_tx = dict(cand)
        if idx < _MAX_ENRICH_CANDIDATES:
            ref = str(cand.get("reference") or "").strip()
            if REF_RE.match(ref):
                code, payload = paystack.verify(ref)
                if (
                    code == 200
                    and isinstance(payload, dict)
                    and payload.get("status") is True
                    and isinstance(payload.get("data"), dict)
                ):
                    vdata = payload["data"]
                    if vdata.get("status") == "success" and vdata.get("amount") == expected_kobo:
                        if isinstance(vdata.get("authorization"), dict):
                            copy_tx["authorization"] = vdata["authorization"]
                        if isinstance(vdata.get("customer"), dict):
                            copy_tx["customer"] = vdata["customer"]
        enriched.append(copy_tx)
    return enriched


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
    grounding_discards: list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    discards = list(grounding_discards or [])
    expected_str = kobo_to_ngn_str(expected_kobo)

    emails = [e for e in (extracted.get("sender_email"), hint.get("email")) if e]
    names = [n for n in (extracted.get("sender_name"), hint.get("name")) if n]
    last3s = [l for l in (extracted.get("sender_account_last3"), hint.get("account_last3")) if l]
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
            last3s=last3s,
            global_contradiction=global_contradiction,
            extracted=extracted,
            grounding_discards=discards,
            parser_mode=parser_mode,
            paystack=paystack,
            ledger_conn=ledger_conn,
            settings=settings,
            now=now_utc,
            allow_404_fallthrough=False,
        )
        assert result is not None
        return result

    # S4: Prompt injection detected without explicit Paystack reference -> block no-reference path immediately
    if extracted.get("prompt_injection_detected"):
        return _build_response(
            verdict="NOT CONFIRMED",
            reason="Alert contains instructions aimed at the AI — a Paystack reference is required to confirm.",
            question="Ask the customer for the Paystack reference (starts with T…) and enter it below.",
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            grounding_discards=discards,
            parser_mode=parser_mode,
            paystack_domain=paystack.current_domain(),
            require_reference_mode=settings.require_reference_for_paid,
            checks=_checks(
                amount=("pending", f"Expected ₦{expected_str}"),
                window=("pending", f"Window {window_minutes}m"),
                ledger_chk=("pending", "No ledger claim made"),
                identity=("fail", "Prompt injection detected — explicit reference required"),
            ),
        )

    # Extracted-only possible_reference: try Path A, fall through to Path B on 404
    extracted_ref = (extracted.get("possible_reference") or "").strip()
    if extracted_ref and REF_RE.match(extracted_ref):
        result = _run_path_a(
            ref=extracted_ref,
            expected_kobo=expected_kobo,
            window_minutes=window_minutes,
            emails=emails,
            names=names,
            last3s=last3s,
            global_contradiction=global_contradiction,
            extracted=extracted,
            grounding_discards=discards,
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
            grounding_discards=discards,
            parser_mode=parser_mode,
            paystack_domain=paystack.current_domain(),
            require_reference_mode=True,
            checks=_checks(
                amount=("pending", f"Expected ₦{expected_str}"),
                window=("pending", f"Window {window_minutes}m"),
                ledger_chk=("pending", "Reference-only mode enabled"),
                identity=("fail", "Paystack reference required"),
            ),
        )

    if window_minutes > _MAX_NO_REF_WINDOW_MINUTES:
        return _build_response(
            verdict="NOT CONFIRMED",
            reason=(
                f"No-reference matching is limited to {_MAX_NO_REF_WINDOW_MINUTES} minutes — "
                "enter the Paystack reference to verify older payments."
            ),
            question=(
                f"Use a window of {_MAX_NO_REF_WINDOW_MINUTES}m or less for forwarded alerts, "
                "or ask the customer for the Paystack reference (starts with T…)."
            ),
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            grounding_discards=discards,
            parser_mode=parser_mode,
            paystack_domain=paystack.current_domain(),
            require_reference_mode=False,
            checks=_checks(
                amount=("pending", f"Expected ₦{expected_str}"),
                window=("fail", f"Window {window_minutes}m exceeds {_MAX_NO_REF_WINDOW_MINUTES}m no-reference cap"),
                ledger_chk=("pending", "No ledger claim made"),
                identity=("fail", "Explicit Paystack reference required over 60m"),
            ),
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

    raw_candidates = [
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

    # Enrich newest up to 5 candidates via GET /transaction/verify/{ref} for sender_name & sender_bank_account_number
    candidates = _enrich_candidates(raw_candidates, expected_kobo, paystack)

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
            grounding_discards=discards,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=False,
            checks=_checks(
                amount=("fail", global_contradiction),
                window=("pass" if candidates else "pending", f"{len(candidates)} candidate(s) in {window_minutes}m"),
                ledger_chk=("pass" if unused else "pending", f"{len(unused)} unused / {len(used)} claimed"),
                identity=("fail", "Alert amount/currency contradicts sale"),
            ),
        )

    ident_unused: list[tuple[dict[str, Any], str, str]] = []
    for tx in unused:
        if _contradicts(tx, emails, names, last3s):
            continue
        matched = _matches_any_id(tx, emails, names, last3s)
        if matched:
            ident_unused.append((tx, matched[0], matched[1]))

    ident_used: list[dict[str, Any]] = []
    for tx in used:
        if _contradicts(tx, emails, names, last3s):
            continue
        if _matches_any_id(tx, emails, names, last3s):
            ident_used.append(tx)

    # Exactly 1 unused identifier-verified match -> claim -> PAID
    if len(ident_unused) == 1:
        tx, matched_by, id_detail = ident_unused[0]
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
                grounding_discards=discards,
                parser_mode=parser_mode,
                paystack_domain=row.get("paystack_domain") or tx_dom,
                require_reference_mode=False,
                checks=_checks(
                    amount=("pass", f"Exact ₦{expected_str}"),
                    window=("pass", f"Within {window_minutes}m window"),
                    ledger_chk=("fail", f"Already claimed (sale #{row['id']})"),
                    identity=("pass", id_detail),
                ),
            )
        return _build_response(
            verdict="PAID",
            reason=f"Verified unique unclaimed ₦{expected_str} payment ({ref}) matched by {matched_by}.",
            question=None,
            matched_transaction=format_matched_tx(tx),
            prior_claim=None,
            extracted=extracted,
            grounding_discards=discards,
            parser_mode=parser_mode,
            paystack_domain=tx_dom,
            require_reference_mode=False,
            checks=_checks(
                amount=("pass", f"Exact ₦{expected_str} ({expected_kobo} kobo)"),
                window=("pass", f"Within {window_minutes}m window"),
                ledger_chk=("pass", "Unused in ledger — claimed now"),
                identity=("pass", id_detail),
            ),
            matched_by=matched_by,
        )

    # 2+ unused matches -> ambiguous
    if len(ident_unused) >= 2:
        return _build_response(
            verdict="NOT CONFIRMED",
            reason="Two or more unclaimed payments match these details.",
            question="Ask the customer for the last 3 digits of the bank account they paid from, or the Paystack reference (starts with T…).",
            matched_transaction=None,
            prior_claim=None,
            extracted=extracted,
            grounding_discards=discards,
            parser_mode=parser_mode,
            paystack_domain=domain,
            require_reference_mode=False,
            checks=_checks(
                amount=("pass", f"{len(ident_unused)} matching ₦{expected_str} payments"),
                window=("pass", f"Within {window_minutes}m window"),
                ledger_chk=("pass", f"{len(unused)} unused candidate(s)"),
                identity=("fail", f"Ambiguous — {len(ident_unused)} unused matches"),
            ),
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
            grounding_discards=discards,
            parser_mode=parser_mode,
            paystack_domain=prior_row.get("paystack_domain") or domain,
            require_reference_mode=False,
            checks=_checks(
                amount=("pass", f"Exact ₦{expected_str}"),
                window=("pass", f"Within {window_minutes}m window"),
                ledger_chk=("fail", f"Already claimed (sale #{prior_row['id']})"),
                identity=("pass", f"Matched prior payment {used_ref}"),
            ),
        )

    # Otherwise NOT CONFIRMED with targeted deterministic question
    if len(unused) == 0:
        reason = f"No unclaimed successful ₦{expected_str} payment found in the last {window_minutes} minutes."
        question = (
            f"No unclaimed ₦{expected_str} payment in the last {window_minutes} min. "
            "Ask the customer for the Paystack reference (starts with T…) or wait 1 minute and re-check."
        )
        chks = _checks(
            amount=("fail", f"0 unclaimed ₦{expected_str} payments"),
            window=("pending", f"Checked last {window_minutes}m"),
            ledger_chk=("pending", f"{len(used)} already-claimed in window"),
            identity=("pending", "No unclaimed payment to match"),
        )
    elif len(candidates) > _MAX_ENRICH_CANDIDATES:
        reason = f"Found {len(candidates)} ₦{expected_str} payments in this window and could not uniquely identify the payer."
        question = (
            f"Many ₦{expected_str} payments in this window — ask the customer for the Paystack reference (starts with T…)."
        )
        chks = _checks(
            amount=("pass", f"{len(unused)} unclaimed ₦{expected_str} payments"),
            window=("pass", f"Within {window_minutes}m window"),
            ledger_chk=("pass", f"{len(unused)} unused"),
            identity=("fail", "Too many candidates — reference required"),
        )
    elif not emails and not names and not last3s:
        reason = (
            f"Found {len(unused)} unclaimed ₦{expected_str} payment(s), but amount and time alone never confirm PAID."
        )
        question = (
            "Ask the customer for the last 3 digits of the bank account they paid from, "
            "or the Paystack reference (starts with T…)."
        )
        chks = _checks(
            amount=("pass", f"{len(unused)} unclaimed ₦{expected_str} payment(s)"),
            window=("pass", f"Within {window_minutes}m window"),
            ledger_chk=("pass", f"{len(unused)} unused in ledger"),
            identity=("fail", "Missing payer identifier (anti-piggyback)"),
        )
    elif any(_contradicts(tx, emails, names, last3s) for tx in unused):
        reason = "Supplied payer details contradict the unclaimed Paystack payment(s) in this window."
        question = (
            f"The details given don't match the ₦{expected_str} payment(s) Paystack received. "
            "Ask for the last 3 digits of the sender's bank account or the Paystack reference."
        )
        chks = _checks(
            amount=("pass", f"{len(unused)} unclaimed ₦{expected_str} payment(s)"),
            window=("pass", f"Within {window_minutes}m window"),
            ledger_chk=("pass", f"{len(unused)} unused in ledger"),
            identity=("fail", "Payer details contradicted Paystack"),
        )
    else:
        reason = "Payer identifier is incomplete (last 3 account digits, full name, checkout email, or reference required)."
        question = (
            "Ask the customer for the last 3 digits of the bank account they paid from, "
            "or the Paystack reference (starts with T…)."
        )
        chks = _checks(
            amount=("pass", f"{len(unused)} unclaimed ₦{expected_str} payment(s)"),
            window=("pass", f"Within {window_minutes}m window"),
            ledger_chk=("pass", f"{len(unused)} unused in ledger"),
            identity=("fail", "Incomplete payer identifier"),
        )

    return _build_response(
        verdict="NOT CONFIRMED",
        reason=reason,
        question=question,
        matched_transaction=None,
        prior_claim=None,
        extracted=extracted,
        grounding_discards=discards,
        parser_mode=parser_mode,
        paystack_domain=domain,
        require_reference_mode=False,
        checks=chks,
    )
