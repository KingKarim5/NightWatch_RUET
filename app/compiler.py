from __future__ import annotations

import re
from typing import Any

from app.models import (
    CompilationError,
    CompiledRule,
    CompiledRuleset,
    ConditionAll,
    ConditionAny,
    ConditionLeaf,
    ConditionNode,
    ConditionNot,
)

# ---------------------------------------------------------------------------
# Quote masking / unmasking
# ---------------------------------------------------------------------------

_QUOTE_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _mask_quotes(text: str) -> tuple[str, list[str]]:
    quotes: list[str] = []

    def _repl(m: re.Match[str]) -> str:
        idx = len(quotes)
        quotes.append(m.group(1).replace('\\"', '"'))
        return f"__Q{idx}__"

    return _QUOTE_RE.sub(_repl, text), quotes


def _unmask_value(token: str, quotes: list[str]) -> str:
    m = re.fullmatch(r"__Q(\d+)__", token.strip())
    if m:
        return quotes[int(m.group(1))]
    return token


# ---------------------------------------------------------------------------
# Outcome extraction
# ---------------------------------------------------------------------------

_DECISION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bapprove\s+it\b", re.I), "APPROVE"),
    (re.compile(r"\bhold\s+it(?:\s*\(\s*for\s+the\s+analysts\s*\)|\s+for\s+the\s+analysts)?\b", re.I), "HOLD"),
    (re.compile(r"\bdecline\s+it\b", re.I), "DECLINE"),
]

_REASON_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bas\s+(?:an?\s+)?account\s+takeover\b", re.I), "ACCOUNT_TAKEOVER"),
    (re.compile(r"\bas\s+(?:an?\s+)?mule\s+activity\b", re.I), "MULE_ACTIVITY"),
    (re.compile(r"\bas\s+(?:an?\s+)?social\s+engineering\s+scam\b", re.I), "SOCIAL_ENGINEERING_SCAM"),
    (re.compile(r"\bas\s+(?:an?\s+)?card\s+testing\b", re.I), "CARD_TESTING"),
    (re.compile(r"\bas\s+(?:an?\s+)?dormant\s+reactivation\b", re.I), "DORMANT_REACTIVATION"),
    (re.compile(r"\bwith\s+no\s+fraud\s+reason\b", re.I), "NONE"),
]

_STOP_TRUE_RE = re.compile(r"\b(?:don't|do\s+not)\s+check\s+any\s+further\s+rules\b", re.I)
_STOP_FALSE_RE = re.compile(r"\bkeep\s+checking\s+the\s+rest\b", re.I)
_FREEZE_RE = re.compile(r"\bfreeze\s+the\s+account\b", re.I)


def _parse_outcome_fields(text: str) -> tuple[str, str, bool, bool]:
    decision: str | None = None
    for pat, dec in _DECISION_PATTERNS:
        if pat.search(text):
            decision = dec
            break
    if decision is None:
        raise CompilationError(f"Missing outcome decision in rule: {text}")

    reason: str | None = None
    for pat, rsn in _REASON_PATTERNS:
        if pat.search(text):
            reason = rsn
            break
    if reason is None:
        raise CompilationError(f"Missing outcome reason in rule: {text}")

    freeze = bool(_FREEZE_RE.search(text)) and decision == "DECLINE"
    if _STOP_TRUE_RE.search(text):
        stop = True
    elif _STOP_FALSE_RE.search(text):
        stop = False
    else:
        raise CompilationError(f"Missing stop flag in rule: {text}")
    return decision, reason, freeze, stop


def _split_condition_and_outcome(masked_text: str) -> tuple[str, str]:
    """Extract condition clause and outcome text regardless of ordering."""
    # Case 1: Condition first: "If <COND>, [then] <OUTCOME>" or "When <COND>, [then] <OUTCOME>"
    m_cond_first = re.match(
        r"^\s*(?:if|when)\s+(.+?)\s*,\s*(?:then\s+)?((?:approve|hold|decline)\s+it\b.*)$",
        masked_text,
        re.I | re.S,
    )
    if m_cond_first:
        cond_part = m_cond_first.group(1).strip()
        outcome_part = m_cond_first.group(2).strip()
        return cond_part, outcome_part

    # Also allow condition-first without comma before 'then'
    m_cond_then = re.match(
        r"^\s*(?:if|when)\s+(.+?)\s+\bthen\s+((?:approve|hold|decline)\s+it\b.*)$",
        masked_text,
        re.I | re.S,
    )
    if m_cond_then:
        return m_cond_then.group(1).strip(), m_cond_then.group(2).strip()

    # Case 2: Outcome first: "<OUTCOME_HEAD> when/if <COND>. <STOP_SENTENCE>"
    m_out_first = re.match(
        r"^\s*((?:approve|hold|decline)\s+it\b.+?)\s+\b(?:when|if)\b\s+(.+)$",
        masked_text,
        re.I | re.S,
    )
    if m_out_first:
        out_head = m_out_first.group(1).strip()
        rest = m_out_first.group(2).strip()
        # Look for trailing stop sentence after period or semicolon
        m_stop_tail = re.search(
            r"(?:[.;]\s*(?:once\s+that\s+matches\s*,\s*)?|(?:,\s*(?:and\s+)?))((?:(?:don't|do\s+not)\s+check\s+any\s+further\s+rules|keep\s+checking\s+the\s+rest)\.?)\s*$",
            rest,
            re.I | re.S,
        )
        if m_stop_tail:
            cond_part = rest[: m_stop_tail.start()].strip().rstrip(".")
            outcome_part = out_head + " " + m_stop_tail.group(1).strip()
            return cond_part, outcome_part
        # Check if stop was already inside out_head
        if _STOP_TRUE_RE.search(out_head) or _STOP_FALSE_RE.search(out_head):
            return rest.rstrip("."), out_head

    raise CompilationError(f"Could not split condition and outcome: {masked_text}")


# ---------------------------------------------------------------------------
# Enum and literal parsers
# ---------------------------------------------------------------------------

_ENUM_PHRASES: list[tuple[re.Pattern[str], str]] = [
    # Rails
    (re.compile(r"^(?:sent\s+(?:by|via|over)\s+)?NPSB$", re.I), "NPSB"),
    (re.compile(r"^(?:sent\s+(?:by|via|over)\s+)?BEFTN$", re.I), "BEFTN"),
    (re.compile(r"^(?:sent\s+(?:by|via|over)\s+)?RTGS$", re.I), "RTGS"),
    (re.compile(r"^(?:sent\s+(?:by|via|over)\s+)?INTERNAL$", re.I), "INTERNAL"),
    # Entry modes
    (re.compile(r"^ONLINE$", re.I), "ONLINE"),
    (re.compile(r"^(?:POS|point\s+of\s+sale)$", re.I), "POS"),
    # Verdicts
    (re.compile(r"^FRAUD$", re.I), "FRAUD"),
    (re.compile(r"^LEGIT$", re.I), "LEGIT"),
    # Segments
    (re.compile(r"^(?:a\s+)?student(?:\s+customers?)?$", re.I), "STUDENT"),
    (re.compile(r"^(?:a\s+)?salaried(?:\s+customers?)?$", re.I), "SALARIED"),
    (re.compile(r"^(?:a\s+)?business(?:\s+customers?)?$", re.I), "BUSINESS"),
    (re.compile(r"^(?:an?\s+)?elderly(?:\s+customers?)?$", re.I), "ELDERLY"),
    (re.compile(r"^(?:an?\s+)?expat[\s_]+famil(?:y|ies)(?:\s+customers?)?$", re.I), "EXPAT_FAMILY"),
    (re.compile(r"^(?:a\s+)?general(?:\s+customers?)?$", re.I), "GENERAL"),
    # Age bands
    (re.compile(r"^(?:aged\s+)?18\s*(?:-|to)\s*25$", re.I), "18-25"),
    (re.compile(r"^(?:aged\s+)?26\s*(?:-|to)\s*35$", re.I), "26-35"),
    (re.compile(r"^(?:aged\s+)?36\s*(?:-|to)\s*45$", re.I), "36-45"),
    (re.compile(r"^(?:aged\s+)?46\s*(?:-|to)\s*59$", re.I), "46-59"),
    (re.compile(r"^(?:aged\s+60\s+or\s+more|60\+)$", re.I), "60+"),
    # Event types
    (re.compile(r"^(?:a\s+)?login$", re.I), "LOGIN"),
    (re.compile(r"^(?:a\s+)?device\s+change$", re.I), "DEVICE_CHANGE"),
    (re.compile(r"^(?:a\s+)?SIM\s+swap$", re.I), "SIM_SWAP"),
    (re.compile(r"^(?:a\s+)?password\s+reset$", re.I), "PASSWORD_RESET"),
    (re.compile(r"^(?:a\s+)?beneficiary\s+add$", re.I), "BENEFICIARY_ADD"),
    (re.compile(r"^(?:a\s+)?transfer$", re.I), "TRANSFER"),
    (re.compile(r"^(?:an?\s+)?MFS\s+cash[\s-]*out$", re.I), "MFS_CASHOUT"),
    (re.compile(r"^(?:a\s+)?card\s+payment$", re.I), "CARD_TXN"),
    (re.compile(r"^(?:a\s+)?bill\s+payment$", re.I), "BILL_PAY"),
    (re.compile(r"^(?:a\s+)?salary\s+credit$", re.I), "SALARY_CREDIT"),
    (re.compile(r"^(?:an?\s+)?incoming\s+remittance$", re.I), "REMITTANCE_IN"),
    (re.compile(r"^(?:an?\s+)?analyst\s+verdict$", re.I), "ANALYST_VERDICT"),
]


def _parse_literal(raw: str, quotes: list[str]) -> Any:
    s = raw.strip().rstrip(".,;")
    # Explicit type annotations: "the number 1", "the string __Q0__"
    m_num = re.fullmatch(r"(?:the\s+)?number\s+(-?\d+)", s, re.I)
    if m_num:
        return int(m_num.group(1))
    m_str = re.fullmatch(r"(?:the\s+)?string\s+(__Q\d+__)", s, re.I)
    if m_str:
        return _unmask_value(m_str.group(1), quotes)
    m_q = re.fullmatch(r"__Q(\d+)__", s)
    if m_q:
        return quotes[int(m_q.group(1))]
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    m_int = re.fullmatch(r"(-?\d+)(?:\s+(?:taka|minutes?|mins?|times?|days?|hours?|points?))?", s, re.I)
    if m_int:
        return int(m_int.group(1))
    for pat, enum_val in _ENUM_PHRASES:
        if pat.fullmatch(s):
            return enum_val
    return s


def _parse_list_values(raw: str, quotes: list[str]) -> list[Any]:
    s = raw.strip()
    if re.search(r"\bempty\s+list\b", s, re.I):
        return []
    # Remove optional leading colon
    s = s.lstrip(":").strip()
    # Split on commas and/or trailing "and"/"or" between list items
    parts = [p.strip() for p in re.split(r"\s*,\s*|\s+(?:and|or)\s+", s) if p.strip()]
    return [_parse_literal(p, quotes) for p in parts]


# ---------------------------------------------------------------------------
# Keyword Table (§2) Matching
# ---------------------------------------------------------------------------

_EXACT_FEATURE_WINDOW_TABLE: dict[str, set[int]] = {
    "f.failed_logins": {20, 30, 45, 60},
    "f.out_count": {10, 15, 20, 25, 30},
    "f.out_sum": {15, 30, 60, 90},
}


def _match_fact_subject(subject_raw: str) -> str:
    """Map a normalized subject phrase (quotes masked) to a §2 keyword or '__unknown__'."""
    s = re.sub(r"\s+", " ", subject_raw.strip())
    # Strip trailing/leading noise words
    s_low = s.lower()
    # Remove parenthetical explanations for outgoing payments etc., keep note of contents
    s_no_paren = re.sub(r"\([^)]*\)", "", s_low)
    s_no_paren = re.sub(r"\s+", " ", s_no_paren).strip()

    # --- Event fields (36) ---
    # Check specific event fields before generic ones
    if re.search(r"\b(?:event\s+type|type\s+of\s+(?:this\s+)?event)\b", s_no_paren):
        return "event.type"
    if re.search(r"\b(?:first[\s_]+seen\s+date|date\s+this\s+customer\s+first\s+paid)\b", s_no_paren):
        return "event.counterparty.first_seen"
    if re.search(r"\bhow\s+many\s+days\s+ago\b.*\bfirst\s+paid\b|\bdays\s+since\s+first\s+pay", s_no_paren):
        return "counterparty.first_seen_days"

    # Built-in facts (8)
    if re.search(r"\b(?:available\s+balance|could\s+still\s+spend|account\s+balance)\b", s_no_paren):
        return "account.balance"
    if re.search(r"\b(?:dhaka\s+hour|hour\s+in\s+dhaka|hour\s+a\s+clock\s+in\s+dhaka|transaction\s+hour|hour\s+when\s+the\s+event)\b", s_no_paren):
        return "txn.hour"
    if re.search(r"\b(?:home\s+(?:city|district|geo)\b.*\b(?:is|matches|same)|is\s+the\s+customer's\s+home\s+(?:city|district)|whether\s+geo\s+is\s+(?:exactly\s+)?home)\b", s_no_paren):
        return "txn.geo_is_home"
    if re.search(r"\b(?:percentage\s+of\s+(?:the\s+)?(?:customer's\s+)?average\s+monthly|pct\s+of\s+monthly)\b", s_no_paren):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"\b(?:payee\s+is\s+new|never\s+paid\s+(?:this\s+payee\s+)?before)\b", s_no_paren):
        return "counterparty.is_new"
    if re.search(r"\b(?:confirmed\s+(?:as\s+)?(?:a\s+)?fraud(?:ster)?)\b", s_no_paren):
        return "counterparty.confirmed_fraud"
    if re.search(r"\bminutes\b.*\b(?:added\s+(?:this\s+)?payee|beneficiary)\b|\bsince\b.*\badded\s+(?:this\s+)?payee\s+as\s+a\s+beneficiary\b", s_no_paren):
        return "counterparty.mins_since_beneficiary_add"

    # Latest-value features (4)
    if re.search(r"\b(?:latest|last)\b.*\bmemo\b", s_no_paren):
        if re.search(r"\b(?:outgoing|cash[\s-]*out)\b", s_no_paren):
            return "f.last_out_memo"
        if re.search(r"\btransfer", s_no_paren):
            return "f.last_memo"
        return "f.last_out_memo"
    if re.search(r"\b(?:latest|last)\b.*\b(?:password\s+reset\s+method|reset\s+method|method\s+of\s+the\s+latest\s+earlier\s+event\s+among\s+the\s+password\s+resets)\b", s_no_paren):
        return "f.last_reset_method"
    if re.search(r"\b(?:new\s+device(?:\s+id)?\s+of\s+the\s+latest|latest.*device\s+change.*new\s+device)\b", s_no_paren):
        return "f.new_device"

    # Minutes-since features (6)
    if re.search(r"\b(?:minutes|mins)\b.*\bsim\s+swap\b|\bsim(?:\s+card)?\s+(?:was\s+)?swapped\b|\b(?:latest|last)\b.*\bsim\s+swap\b", s_no_paren):
        return "f.mins_since_sim_swap"
    if re.search(r"\b(?:minutes|mins)\b.*\bdevice\s+change\b|\bdevice\s+(?:was\s+)?changed\b|\b(?:latest|last)\b.*\bdevice\s+change\b", s_no_paren):
        return "f.mins_since_device_change"
    if re.search(r"\b(?:minutes|mins)\b.*\bpassword\s+reset\b|\bpassword\s+(?:was\s+)?reset\b|\b(?:latest|last)\b.*\bpassword\s+reset\b", s_no_paren):
        return "f.mins_since_reset"
    if re.search(r"\b(?:minutes|mins)\b.*\bfailed\s+login\b|\b(?:latest|last)\b.*\bfailed\s+(?:to\s+)?log\s*in|\bfailed\s+login\s+was\b", s_no_paren):
        return "f.mins_since_fail"
    if re.search(r"\b(?:minutes|mins)\b.*\b(?:successful\s+login|login)\b|\b(?:latest|last)\b.*\blogin\b", s_no_paren):
        return "f.mins_since_login"
    if re.search(r"\b(?:minutes|mins)\b.*\b(?:outgoing\s+payment|last\s+outgoing)\b|\b(?:latest|last)\b.*\boutgoing\s+payment\b", s_no_paren):
        return "f.mins_since_out"

    # Windowed features: extract explicit window in minutes!
    m_win = re.search(r"\b(\d+)\s+minutes?\b", s_no_paren)
    win = int(m_win.group(1)) if m_win else None
    inc = bool(re.search(r"\b(?:including\s+this\s+event|also\s+counts?)\b", s_no_paren))

    if win is not None:
        # Different agents
        if re.search(r"\bdifferent\b.*\bagent", s_no_paren) and "cash" in s_no_paren:
            return "f.agents_90m" if (win == 90 and inc) else "__unknown__"
        # Bill payments count
        if re.search(r"\bbill\s+payments?\b", s_no_paren) and "outgoing" not in s_no_paren:
            return "f.bills_20m" if (win == 20 and not inc) else "__unknown__"
        # Small card payments
        if re.search(r"\bcard\s+payments?\b", s_no_paren) and re.search(r"\b100\b|\bsmall\b", s_no_paren):
            return "f.small_card_10m" if (win == 10 and not inc) else "__unknown__"
        # Max card amount
        if re.search(r"\b(?:largest|max(?:imum)?)\b.*\bcard\b", s_no_paren):
            if win == 120 and inc:
                return "f.card_max_120m"
            if win == 30 and not inc:
                return "f.card_max_30m"
            return "__unknown__"
        # Card payment counts
        if re.search(r"\bcard\s+payments?\b", s_no_paren) and "outgoing" not in s_no_paren:
            card_cnt_map = {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"}
            return card_cnt_map[win] if (win in card_cnt_map and not inc) else "__unknown__"
        # Cash-outs max / counts
        if re.search(r"\b(?:largest|max(?:imum)?)\b.*\bcash[\s-]*out", s_no_paren):
            return "f.cash_max_45m" if (win == 45 and not inc) else "__unknown__"
        if re.search(r"\bcash[\s-]*outs?\b", s_no_paren) and "outgoing" not in s_no_paren:
            if "customer" in s_no_paren:
                return "f.cash_count_60m" if (win == 60 and not inc) else "__unknown__"
            if "account" in s_no_paren:
                return "f.cashouts_10m" if (win == 10 and not inc) else "__unknown__"
            return "__unknown__"
        # Different senders / payers to same payee
        if re.search(r"\bdifferent\b.*\b(?:account|sender|payer)", s_no_paren) and "payee" in s_no_paren:
            if inc:
                if win == 15:
                    return "f.senders_15m"
                if win == 30:
                    return "f.cp_senders_30m"
                if win == 60:
                    return "f.senders_to_cp_60m"
                return "__unknown__"
            else:
                return "f.payers_60m" if win == 60 else "__unknown__"
        # Customer amount over transfers or logins
        if re.search(r"\b(?:sum|total\s+amount)\b.*\btransfers?\s+or\s+logins?\b", s_no_paren):
            return "f.cust_amt_60m" if (win == 60 and not inc) else "__unknown__"
        # Device big transfers/cashouts >= 10000
        if re.search(r"\bdevice\b.*\b(?:10000|transfers?\s+or\s+mfs\s+cash[\s-]*outs?)\b", s_no_paren):
            return "f.dev_big_60m" if (win == 60 and not inc) else "__unknown__"
        # Device failed logins
        if re.search(r"\bdevice\b.*\bfail(?:ed)?\b.*\blog\s*in", s_no_paren) or re.search(r"\bfail(?:ed)?\s+logins?\b.*\bsame\s+device\b", s_no_paren):
            return "f.dev_fail_30m" if (win == 30 and not inc) else "__unknown__"
        # Device different people
        if re.search(r"\bdifferent\b.*\bcustomer", s_no_paren) and "device" in s_no_paren:
            return "f.dev_people_60m" if (win == 60 and not inc) else "__unknown__"
        # Customer different devices
        if re.search(r"\bdifferent\b.*\bdevice", s_no_paren) and "customer" in s_no_paren:
            return "f.devices_60m" if (win == 60 and not inc) else "__unknown__"
        # Customer failed logins
        if re.search(r"\bfail(?:ed)?\s+(?:to\s+)?log\s*in|\bfailed\s+logins?\b", s_no_paren):
            if inc:
                return "__unknown__"
            if win == 25:
                return "f.failed_25m"
            if win in _EXACT_FEATURE_WINDOW_TABLE["f.failed_logins"]:
                return f"f.failed_logins_{win}m"
            return "__unknown__"
        # Sum of new-payee transfers
        if re.search(r"\bsum\b.*\btransfers?\b.*\b(?:never\s+paid|first[\s_]*seen|new\s+payee)", s_no_paren):
            return "f.out_new_sum_90m" if (win == 90 and not inc) else "__unknown__"
        # Largest transfer
        if re.search(r"\b(?:largest|max(?:imum)?)\b.*\btransfer", s_no_paren):
            return "f.tr_max_60m" if (win == 60 and not inc) else "__unknown__"
        # Outgoing payments sum
        if re.search(r"\bsum\b|\btotal\s+amount\b", s_no_paren) and "outgoing payment" in s_no_paren:
            if inc:
                return "f.out_sum_30m_inc" if win == 30 else "__unknown__"
            if win in _EXACT_FEATURE_WINDOW_TABLE["f.out_sum"]:
                return f"f.out_sum_{win}m"
            return "__unknown__"
        # Outgoing payments count
        if "outgoing payment" in s_no_paren:
            if inc:
                return "__unknown__"
            if win == 60:
                return "f.out_cnt_60m"
            if win in _EXACT_FEATURE_WINDOW_TABLE["f.out_count"]:
                return f"f.out_count_{win}m"
            return "__unknown__"

    # --- Event fields exact phrases ---
    # Reject explicitly unknown concepts immediately before general field matches
    if re.search(r"\b(?:risk\s+score|fraud\s+score|credit\s+score|trust\s+score|velocity\s+score|score|rating|tier)\b", s_no_paren):
        return "__unknown__"

    # Order specific before general; do NOT let possessive "<entity>'s <other noun>" match "<entity>.id"!
    event_field_patterns: list[tuple[re.Pattern[str], str]] = [
        (re.compile(r"\b(?:customer(?:'s)?\s+)?account\s+age(?:\s+in\s+days)?\b|\bdays\s+since\s+the\s+account\s+was\s+opened\b"), "event.customer.account_age_days"),
        (re.compile(r"\bdays\s+since\s+(?:the\s+)?customer(?:'s)?\s+last\s+activity\b|\blast\s+active\s+days\b"), "event.customer.last_active_days"),
        (re.compile(r"\baverage\s+monthly\s+outgoing(?:\s+amount)?\b"), "event.customer.avg_monthly_out"),
        (re.compile(r"\bcustomer(?:'s)?\s+segment\b"), "event.customer.segment"),
        (re.compile(r"\bcustomer(?:'s)?\s+age\s+band\b"), "event.customer.age_band"),
        (re.compile(r"\bcustomer(?:'s)?\s+(?:usual\s+city|home\s+(?:city|district|geo))\b"), "event.customer.home_geo"),
        (re.compile(r"^(?:whether\s+)?(?:the\s+)?customer(?:'s\s+id|\s+id)?$"), "event.customer.id"),
        (re.compile(r"\b(?:payee(?:'s)?|counterparty(?:'s)?)\s+account(?:\s+id)?\b"), "event.counterparty.account_id"),
        (re.compile(r"\b(?:payee(?:'s)?|counterparty(?:'s)?)\s+bank\b"), "event.counterparty.bank"),
        (re.compile(r"\b(?:payee(?:'s)?|counterparty(?:'s)?)\s+name\b"), "event.counterparty.name"),
        (re.compile(r"\bsaved\s+payee(?:'s)?\s+account|\bbeneficiary(?:'s)?\s+account\b"), "event.beneficiary.account_id"),
        (re.compile(r"\bsaved\s+payee(?:'s)?\s+bank|\bbeneficiary(?:'s)?\s+bank\b"), "event.beneficiary.bank"),
        (re.compile(r"\bsaved\s+payee(?:'s)?\s+name|\bbeneficiary(?:'s)?\s+name\b"), "event.beneficiary.name"),
        (re.compile(r"\bmerchant(?:'s)?\s+category\b|\bwhat\s+the\s+merchant\s+sells\b"), "event.merchant.category"),
        (re.compile(r"\bmerchant(?:'s)?\s+country\b"), "event.merchant.country"),
        (re.compile(r"^(?:the\s+)?merchant(?:\s+id|'s\s+id)?$"), "event.merchant.id"),
        (re.compile(r"\bentry\s+mode\b|\bhow\s+the\s+card\s+was\s+used\b"), "event.entry_mode"),
        (re.compile(r"^(?:the\s+)?card(?:\s+id|\s+used)?$"), "event.card_id"),
        (re.compile(r"\bbiller\s+category\b|\bkind\s+of\s+bill\b"), "event.biller_category"),
        (re.compile(r"^(?:the\s+)?(?:mfs\s+)?agent(?:\s+id|\s+who\s+paid\s+the\s+cash\s+out)?$"), "event.agent_id"),
        (re.compile(r"\bsource\s+country\b|\bwhere\s+the\s+remittance\s+came\s+from\b"), "event.source_country"),
        (re.compile(r"\bwho\s+paid\s+the\s+salary\b|\bsalary\s+source\b"), "event.source"),
        (re.compile(r"\bold\s+device(?:\s+id)?\b|\bdevice\s+before\s+the\s+change\b"), "event.old_device_id"),
        (re.compile(r"\bnew\s+device(?:\s+id)?\b|\bdevice\s+after\s+the\s+change\b"), "event.new_device_id"),
        (re.compile(r"^(?:the\s+)?device(?:\s+id|\s+used)?$"), "event.device_id"),
        (re.compile(r"\b(?:transfer\s+)?rail\b"), "event.rail"),
        (re.compile(r"^(?:the\s+)?(?:event\s+)?memo$"), "event.memo"),
        (re.compile(r"^(?:the\s+)?(?:city|district|place|geo)(?:\s+where\s+this\s+event\s+was\s+made)?$"), "event.geo"),
        (re.compile(r"\bpassword\s+reset\s+method\b|\bhow\s+the\s+password\s+was\s+reset\b|\breset\s+method\b"), "event.method"),
        (re.compile(r"\bwhether\s+the\s+login\s+worked\b|\blogin\s+success\b"), "event.success"),
        (re.compile(r"\bref(?:erence)?\s+seq\b"), "event.ref_seq"),
        (re.compile(r"\banalyst\s+verdict\b|\bverdict\b"), "event.verdict"),
        (re.compile(r"^(?:the\s+)?(?:customer's\s+own\s+)?account(?:\s+id)?$"), "event.account_id"),
        (re.compile(r"^(?:the\s+)?(?:event\s+|transaction\s+|payment\s+|transfer\s+)?amount$"), "event.amount"),
    ]
    for pat, kw in event_field_patterns:
        if pat.search(s_no_paren):
            return kw

    return "__unknown__"


# ---------------------------------------------------------------------------
# Leaf parser
# ---------------------------------------------------------------------------

def _parse_numeric_comparison(op_phrase: str, quotes: list[str]) -> tuple[str, int] | None:
    s = op_phrase.strip()
    m = re.fullmatch(r"(-?\d+)(?:\s+(?:taka|minutes?|mins?|times?|days?|hours?))?\s+or\s+more", s, re.I)
    if m:
        return ("gte", int(m.group(1)))
    m = re.fullmatch(r"at\s+least\s+(-?\d+)(?:\s+(?:taka|minutes?|mins?|times?|days?|hours?))?", s, re.I)
    if m:
        return ("gte", int(m.group(1)))
    m = re.fullmatch(r"(-?\d+)(?:\s+(?:taka|minutes?|mins?|times?|days?|hours?))?\s+or\s+less", s, re.I)
    if m:
        return ("lte", int(m.group(1)))
    m = re.fullmatch(r"(?:no\s+more\s+than|at\s+most)\s+(-?\d+)(?:\s+(?:taka|minutes?|mins?|times?|days?|hours?))?", s, re.I)
    if m:
        return ("lte", int(m.group(1)))
    m = re.fullmatch(r"more\s+than\s+(-?\d+)(?:\s+(?:taka|minutes?|mins?|times?|days?|hours?))?", s, re.I)
    if m:
        return ("gt", int(m.group(1)))
    m = re.fullmatch(r"less\s+than\s+(-?\d+)(?:\s+(?:taka|minutes?|mins?|times?|days?|hours?))?", s, re.I)
    if m:
        return ("lt", int(m.group(1)))
    return None


def _parse_leaf(clause: str, quotes: list[str]) -> ConditionLeaf:
    s = re.sub(r"\s+", " ", clause.strip().rstrip(".,;"))

    # 1. Idiomatic verbal forms from §1.7 & Night 0
    if re.fullmatch(r"(?:it(?:'s|\s+is)\s+a\s+transfer\s+to\s+a\s+payee\s+(?:they|this\s+customer)\s+(?:has|have)\s+never\s+paid\s+before|the\s+payee\s+is\s+new)", s, re.I):
        return ConditionLeaf(fact="counterparty.is_new", op="eq", value=True)

    # e.g. "the transfer is sent by RTGS"
    m_rail = re.fullmatch(r"(?:the\s+transfer\s+is\s+|it\s+is\s+)?sent\s+(?:by|via|over)\s+(.+)", s, re.I)
    if m_rail:
        return ConditionLeaf(fact="event.rail", op="eq", value=_parse_literal(m_rail.group(1), quotes))

    # e.g. "the customer's SIM was swapped 60 minutes ago or less" / "the customer's latest SIM swap was 60 minutes ago or less"
    m_ago = re.fullmatch(
        r"(.+?)\s+(?:was(?:\s+(?:swapped|changed|reset))?|occurred|happened)\s+(?:(?:at\s+least|no\s+more\s+than|at\s+most|more\s+than|less\s+than)\s+)?(-?\d+)\s+minutes\s+ago(?:\s+(or\s+(?:less|more)))?",
        s,
        re.I,
    )
    if m_ago:
        # Match full subject+verb head so "SIM was swapped" is seen by _match_fact_subject
        m_ago_split = re.match(
            r"(.+?(?:\s+(?:was(?:\s+(?:swapped|changed|reset))?|occurred|happened)))\s+(.+?)\s+minutes\s+ago(?:\s+(or\s+(?:less|more)))?$",
            s,
            re.I,
        )
        if m_ago_split:
            subj, num_part, tail = m_ago_split.group(1), m_ago_split.group(2), m_ago_split.group(3)
            fact = _match_fact_subject(subj)
            cmp_phrase = f"{num_part} {tail}" if tail else num_part
            cmp_res = _parse_numeric_comparison(cmp_phrase, quotes)
            if cmp_res:
                return ConditionLeaf(fact=fact, op=cmp_res[0], value=cmp_res[1])

    # e.g. "the customer has failed to log in 2 or more times in the 45 minutes before this event"
    m_verb_cnt = re.fullmatch(
        r"(.+?)\s+(?:has|have|already)?\s*(?:failed\s+to\s+log\s+in|made|sent|paid)\s+(.+?)\s+(?:times?|outgoing\s+payments?(?:\s*\([^)]*\))?|card\s+payments?|bill\s+payments?|MFS\s+cash[\s-]*outs?)\s+(in\s+the\s+\d+\s+minutes?\s+before\s+.+)",
        s,
        re.I,
    )
    if m_verb_cnt:
        subj_head, cmp_raw, win_tail = m_verb_cnt.group(1), m_verb_cnt.group(2), m_verb_cnt.group(3)
        cmp_res = _parse_numeric_comparison(cmp_raw, quotes)
        if cmp_res:
            fact = _match_fact_subject(f"{m_verb_cnt.group(0)}")
            return ConditionLeaf(fact=fact, op=cmp_res[0], value=cmp_res[1])

    # 2. Special operators with list payloads
    m_missing = re.fullmatch(r"(.+?)\s+is\s+missing\s+or\s+null", s, re.I)
    if m_missing:
        return ConditionLeaf(fact=_match_fact_subject(m_missing.group(1)), op="is_missing", value=None)

    m_contains = re.fullmatch(r"(.+?)\s+contains\s+any\s+of\s+these,\s+ignoring\s+case\s*:?\s*(.*)", s, re.I)
    if m_contains:
        fact = _match_fact_subject(m_contains.group(1))
        vals = _parse_list_values(m_contains.group(2), quotes)
        return ConditionLeaf(fact=fact, op="contains_any", value=vals)

    m_in = re.fullmatch(r"(.+?)\s+is\s+one\s+of(?:\s+these)?\s*:?\s*(.*)", s, re.I)
    if m_in:
        fact = _match_fact_subject(m_in.group(1))
        vals = _parse_list_values(m_in.group(2), quotes)
        return ConditionLeaf(fact=fact, op="in", value=vals)

    m_not_in = re.fullmatch(r"(.+?)\s+is\s+none\s+of(?:\s+these)?\s*:?\s*(.*)", s, re.I)
    if m_not_in:
        fact = _match_fact_subject(m_not_in.group(1))
        vals = _parse_list_values(m_not_in.group(2), quotes)
        return ConditionLeaf(fact=fact, op="not_in", value=vals)

    # 3. Binary comparison operators ("is not equal to", "is something other than", "equals", "is ...")
    m_neq = re.fullmatch(r"(.+?)\s+(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than)\s+(.+)", s, re.I)
    if m_neq:
        return ConditionLeaf(
            fact=_match_fact_subject(m_neq.group(1)),
            op="neq",
            value=_parse_literal(m_neq.group(2), quotes),
        )

    m_eq = re.fullmatch(r"(.+?)\s+(?:equals|is\s+equal\s+to)\s+(.+)", s, re.I)
    if m_eq:
        return ConditionLeaf(
            fact=_match_fact_subject(m_eq.group(1)),
            op="eq",
            value=_parse_literal(m_eq.group(2), quotes),
        )

    # Generic "... is <RHS>" (must split on last top-level ' is ' or first ' is ' depending on subject)
    # Use rightmost ' is ' unless subject already contains 'is' inside e.g. 'whether the payee is new is true'
    # Try matching RHS numeric comparison first, then equality!
    is_positions = [m.start() for m in re.finditer(r"\s+is\s+", s, re.I)]
    for pos in reversed(is_positions):
        lhs = s[:pos].strip()
        rhs = s[pos + 4 :].strip()
        cmp_res = _parse_numeric_comparison(rhs, quotes)
        if cmp_res:
            return ConditionLeaf(fact=_match_fact_subject(lhs), op=cmp_res[0], value=cmp_res[1])
        lit_val = _parse_literal(rhs, quotes)
        fact = _match_fact_subject(lhs)
        # Disambiguate shorthand like "it is a card payment" or "the customer is an elderly customer"
        lhs_low = lhs.lower()
        if isinstance(lit_val, str):
            from app.models import AGE_BANDS, ENTRY_MODES, EVENT_TYPES, RAILS, SEGMENTS

            if lit_val in EVENT_TYPES and lhs_low in {"it", "this", "this event", "the event"}:
                fact = "event.type"
            elif lit_val in SEGMENTS and "customer" in lhs_low:
                fact = "event.customer.segment"
            elif lit_val in AGE_BANDS and "customer" in lhs_low:
                fact = "event.customer.age_band"
            elif lit_val in RAILS and lhs_low in {"it", "this", "the transfer", "transfer", "the rail", "rail"}:
                fact = "event.rail"
            elif lit_val in ENTRY_MODES and lhs_low in {"it", "the card payment", "card payment", "entry mode"}:
                fact = "event.entry_mode"
        if fact != "__unknown__" or pos == is_positions[-1]:
            return ConditionLeaf(fact=fact, op="eq", value=lit_val)

    raise CompilationError(f"Unrecognized condition leaf: {clause}")


# ---------------------------------------------------------------------------
# Recursive-descent combinator parser
# ---------------------------------------------------------------------------

def _split_top_level(text: str, sep_kind: str) -> list[str]:
    """Split text at top-level 'and'/'or'/',' ignoring parens, value lists, and nested 'both..and'/'either..or'."""
    parts: list[str] = []
    paren_depth = 0
    both_depth = 0
    either_depth = 0
    in_value_list = False
    i = 0
    last = 0
    n = len(text)

    while i < n:
        ch = text[i]
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            i += 1
            continue
        if paren_depth > 0:
            i += 1
            continue

        rest = text[i:]
        if re.match(r"^both\b", rest, re.I) and (i == 0 or not text[i - 1].isalnum()):
            both_depth += 1
            i += 4
            continue
        if re.match(r"^either\b", rest, re.I) and (i == 0 or not text[i - 1].isalnum()):
            either_depth += 1
            i += 6
            continue

        if re.match(r"^(?:is\s+one\s+of|is\s+none\s+of|contains\s+any\s+of\s+these,\s+ignoring\s+case)\b", rest, re.I):
            in_value_list = True

        # Only split when not inside both/either nesting
        if both_depth == 0 and either_depth == 0:
            if in_value_list:
                # Exit value list only if a separator is followed by a new clause keyword, not a value
                m_sep = re.match(
                    r"^(?:\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or)\s+)(?=(?:the|a|an|it|both|either|all|any|whether|days|minutes|this|their|his|her|its)\b)",
                    rest,
                    re.I,
                )
                if m_sep:
                    in_value_list = False
                    # Fall through to check sep_kind!
                else:
                    i += 1
                    continue

            if sep_kind == "and":
                m = re.match(r"^(?:\s*,\s*and(?:\s+on\s+top\s+of\s+both\s+of\s+those)?\s+|\s+and(?:\s+on\s+top\s+of\s+both\s+of\s+those)?\s+|\s*,\s+)", rest, re.I)
                if m:
                    after = text[i + m.end() :]
                    if not re.match(r"^(?:ignoring\s+case|which\s+is\s+(?:always\s+true|never\s+true))\b", after, re.I):
                        parts.append(text[last:i].strip())
                        i += m.end()
                        last = i
                        continue
            elif sep_kind == "or":
                m = re.match(r"^(?:\s*,\s*or\s+|\s+or\s+|\s*,\s+)", rest, re.I)
                if m:
                    after = text[i + m.end() :]
                    is_phrase_or = bool(
                        re.match(r"^(?:more(?!\s+than)|less(?!\s+than)|null|logins|mfs\s+cash[\s-]*outs?)\b", after, re.I)
                    )
                    if not is_phrase_or and not re.match(r"^(?:ignoring\s+case|which\s+is\s+(?:always\s+true|never\s+true))\b", after, re.I):
                        parts.append(text[last:i].strip())
                        i += m.end()
                        last = i
                        continue
            elif sep_kind == "list":
                m = re.match(r"^(?:\s*,\s*(?:and|or)\s+|\s*,\s*|\s*;\s*)", rest, re.I)
                if m:
                    after = text[i + m.end() :]
                    if not re.match(r"^(?:ignoring\s+case|which\s+is\s+(?:always\s+true|never\s+true))\b", after, re.I):
                        parts.append(text[last:i].strip())
                        i += m.end()
                        last = i
                        continue
        else:
            # Close one level of both/either when encountering matching and/or
            if both_depth > 0 and re.match(r"^\s+and\b", rest, re.I):
                both_depth -= 1
                i += 4
                continue
            if either_depth > 0 and re.match(r"^\s+or\b", rest, re.I):
                either_depth -= 1
                i += 3
                continue

        i += 1

    tail = text[last:].strip()
    if tail:
        parts.append(tail)
    return [p for p in parts if p]


def _find_top_level_keyword(text: str, kw: str) -> int | None:
    """Find the first top-level occurrence of ' and ' or ' or ' respecting nested both/either and parens."""
    paren_depth = 0
    both_depth = 0
    either_depth = 0
    i = 0
    n = len(text)
    pat = re.compile(rf"^\s+{kw}\b", re.I)
    while i < n:
        ch = text[i]
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            i += 1
            continue
        if paren_depth > 0:
            i += 1
            continue
        rest = text[i:]
        if re.match(r"^both\b", rest, re.I) and (i == 0 or not text[i - 1].isalnum()):
            both_depth += 1
            i += 4
            continue
        if re.match(r"^either\b", rest, re.I) and (i == 0 or not text[i - 1].isalnum()):
            either_depth += 1
            i += 6
            continue
        if both_depth == 0 and either_depth == 0:
            m_kw = pat.match(rest)
            if m_kw:
                after = text[i + m_kw.end() :].lstrip()
                if kw == "or" and re.match(r"^(?:more(?!\s+than)|less(?!\s+than)|null|logins|mfs\s+cash[\s-]*outs?)\b", after, re.I):
                    i += 1
                    continue
                return i
        if both_depth > 0 and re.match(r"^\s+and\b", rest, re.I):
            both_depth -= 1
            i += 4
            continue
        if either_depth > 0 and re.match(r"^\s+or\b", rest, re.I):
            either_depth -= 1
            i += 3
            continue
        i += 1
    return None


def _parse_condition(text: str, quotes: list[str]) -> ConditionNode:
    s = text.strip().rstrip(".")
    # Strip trailing/leading redundant grouping commas
    s = s.strip(",").strip()

    # Empty lists of conditions (§1.7)
    if re.fullmatch(r"all\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+are\s+met(?:\s*,\s*which\s+is\s+always\s+true)?)?", s, re.I):
        return ConditionAll(children=[])
    if re.fullmatch(r"(?:any(?:\s+one)?)\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+(?:is|are)\s+met(?:\s*,\s*which\s+is\s+never\s+true)?)?", s, re.I):
        return ConditionAny(children=[])

    # Spoken list blocks: "all of these: ...", "three things come together: ...", "any one of these: ..."
    m_all_list = re.match(
        r"^(?:all\s+of\s+these|(?:two|three|four|five|six|seven|eight|nine|ten|\d+)\s+things(?:\s+come\s+together)?)\s*:\s*(.+)$",
        s,
        re.I | re.S,
    )
    if m_all_list:
        items = _split_top_level(m_all_list.group(1), "list")
        return ConditionAll(children=[_parse_condition(item, quotes) for item in items])

    m_any_list = re.match(
        r"^(?:any\s+one\s+of\s+these|any\s+of\s+these|at\s+least\s+one\s+of\s+these)\s*:\s*(.+)$",
        s,
        re.I | re.S,
    )
    if m_any_list:
        items = _split_top_level(m_any_list.group(1), "list")
        return ConditionAny(children=[_parse_condition(item, quotes) for item in items])

    # Negation: "it is not the case that ..."
    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", s, re.I | re.S)
    if m_not:
        return ConditionNot(child=_parse_condition(m_not.group(1), quotes))

    # "both A and B" (or chained "both A and B and C")
    m_both = re.match(r"^both\s+(.+)$", s, re.I | re.S)
    if m_both:
        inner = m_both.group(1)
        pos = _find_top_level_keyword(inner, "and")
        if pos is not None:
            left = inner[:pos].strip()
            right = inner[pos:].strip()
            right = re.sub(r"^and(?:\s+on\s+top\s+of\s+both\s+of\s+those)?\s+", "", right, flags=re.I)
            left_node = _parse_condition(left, quotes)
            right_node = _parse_condition(right, quotes)
            children: list[ConditionNode] = [left_node]
            if isinstance(right_node, ConditionAll) and not re.match(r"^(?:both|all\s+of)\b", right, re.I):
                children.extend(right_node.children)
            else:
                children.append(right_node)
            return ConditionAll(children=children)

    # "either A or B" (or chained "either A or B or C")
    m_either = re.match(r"^either\s+(.+)$", s, re.I | re.S)
    if m_either:
        inner = m_either.group(1)
        pos = _find_top_level_keyword(inner, "or")
        if pos is not None:
            left = inner[:pos].strip()
            right = inner[pos:].strip()
            right = re.sub(r"^or\s+", "", right, flags=re.I)
            left_node = _parse_condition(left, quotes)
            right_node = _parse_condition(right, quotes)
            children_or: list[ConditionNode] = [left_node]
            if isinstance(right_node, ConditionAny) and not re.match(r"^(?:either|any)\b", right, re.I):
                children_or.extend(right_node.children)
            else:
                children_or.append(right_node)
            return ConditionAny(children=children_or)

    # Flat top-level conjunctions / disjunctions
    and_parts = _split_top_level(s, "and")
    if len(and_parts) > 1:
        return ConditionAll(children=[_parse_condition(p, quotes) for p in and_parts])

    or_parts = _split_top_level(s, "or")
    if len(or_parts) > 1:
        return ConditionAny(children=[_parse_condition(p, quotes) for p in or_parts])

    return _parse_leaf(s, quotes)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def extract_referenced_facts(rule: CompiledRule) -> set[str]:
    facts: set[str] = set()

    def _walk(node: ConditionNode) -> None:
        if isinstance(node, ConditionLeaf):
            facts.add(node.fact)
        elif isinstance(node, (ConditionAll, ConditionAny)):
            for c in node.children:
                _walk(c)
        elif isinstance(node, ConditionNot):
            _walk(node.child)

    _walk(rule.when)
    return facts


def compile_rule_text(rule_id: str, priority: int, enabled: bool, text: str) -> CompiledRule:
    masked, quotes = _mask_quotes(text)
    cond_str, outcome_str = _split_condition_and_outcome(masked)
    decision, reason, freeze, stop = _parse_outcome_fields(outcome_str)
    when = _parse_condition(cond_str, quotes)

    rule = CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop,
        referenced_facts=frozenset(),
    )
    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop,
        referenced_facts=frozenset(extract_referenced_facts(rule)),
    )


def compile_ruleset(rules_obj: dict[str, Any]) -> CompiledRuleset:
    try:
        version = str(rules_obj.get("version", ""))
        default_obj = rules_obj["default"]
        default_decision = default_obj["decision"]
        default_reason = default_obj["reason"]
        compiled_rules: list[CompiledRule] = []
        for raw_rule in rules_obj["rules"]:
            compiled_rules.append(
                compile_rule_text(
                    rule_id=raw_rule["id"],
                    priority=raw_rule["priority"],
                    enabled=raw_rule["enabled"],
                    text=raw_rule["text"],
                )
            )
        return CompiledRuleset(
            version=version,
            default_decision=default_decision,
            default_reason=default_reason,
            rules=compiled_rules,
        )
    except CompilationError:
        raise
    except Exception as exc:
        raise CompilationError(f"Failed to compile ruleset: {exc}") from exc
