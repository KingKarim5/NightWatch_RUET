from __future__ import annotations

import re
from typing import Any

from app.models import (
    AGE_BANDS,
    ENTRY_MODES,
    EVENT_TYPES,
    RAILS,
    SEGMENTS,
    CompilationError,
    CompiledRule,
    CompiledRuleset,
    ConditionAll,
    ConditionAny,
    ConditionLeaf,
    ConditionNode,
    ConditionNot,
)
from app.nw import nlrules as _nw

# ---------------------------------------------------------------------------
# Quote masking / unmasking
# ---------------------------------------------------------------------------

_QUOTE_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _mask_quotes(text: str) -> tuple[str, list[str]]:
    quotes: list[str] = []

    def _repl(m: re.Match[str]) -> str:
        idx = len(quotes)
        raw = m.group(1).replace('\\"', '"').replace("\\\\", "\\")
        quotes.append(raw)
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
    # Condition first: "If/When <COND>, [then] [freeze the account and] <DECISION> it ..."
    m_cond_first = re.match(
        r"^\s*(?:if|when)\s+(.+?)\s*,\s*(?:then\s+)?((?:freeze\s+the\s+account\s*(?:,\s*)?(?:and\s+)?)?(?:approve|hold|decline)\s+it\b.*)$",
        masked_text,
        re.I | re.S,
    )
    if m_cond_first:
        return m_cond_first.group(1).strip(), m_cond_first.group(2).strip()

    m_cond_then = re.match(
        r"^\s*(?:if|when)\s+(.+?)\s+\bthen\s+((?:freeze\s+the\s+account\s*(?:,\s*)?(?:and\s+)?)?(?:approve|hold|decline)\s+it\b.*)$",
        masked_text,
        re.I | re.S,
    )
    if m_cond_then:
        return m_cond_then.group(1).strip(), m_cond_then.group(2).strip()

    # Outcome first: "<OUTCOME_HEAD> when/if <COND>[. [Once that matches,] [Freeze the account and] <STOP>.]"
    m_out_first = re.match(
        r"^\s*((?:freeze\s+the\s+account\s*(?:,\s*)?(?:and\s+)?)?(?:approve|hold|decline)\s+it\b.+?)\s+\b(?:when|if)\b\s+(.+)$",
        masked_text,
        re.I | re.S,
    )
    if m_out_first:
        out_head = m_out_first.group(1).strip()
        rest = m_out_first.group(2).strip()
        m_stop_tail = re.search(
            r"(?:[.;]\s*(?:(?:once\s+that\s+matches|when\s+it\s+matches|if\s+so)\s*,\s*)?|(?:,\s*(?:and\s+)?))((?:freeze\s+the\s+account\s*(?:,\s*)?(?:and\s+)?)?(?:(?:don't|do\s+not)\s+check\s+any\s+further\s+rules|keep\s+checking\s+the\s+rest)\.?)\s*$",
            rest,
            re.I | re.S,
        )
        if m_stop_tail:
            cond_part = rest[: m_stop_tail.start()].strip().rstrip(".")
            outcome_part = out_head + " " + m_stop_tail.group(1).strip()
            return cond_part, outcome_part
        if _STOP_TRUE_RE.search(out_head) or _STOP_FALSE_RE.search(out_head):
            return rest.rstrip("."), out_head

    raise CompilationError(f"Could not split condition and outcome: {masked_text}")


# ---------------------------------------------------------------------------
# Enum and literal parsers
# ---------------------------------------------------------------------------

_ENUM_PHRASES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^(?:sent\s+(?:by|via|over)\s+)?NPSB$", re.I), "NPSB"),
    (re.compile(r"^(?:sent\s+(?:by|via|over)\s+)?BEFTN$", re.I), "BEFTN"),
    (re.compile(r"^(?:sent\s+(?:by|via|over)\s+)?RTGS$", re.I), "RTGS"),
    (re.compile(r"^(?:sent\s+(?:by|via|over)\s+)?INTERNAL$", re.I), "INTERNAL"),
    (re.compile(r"^ONLINE$", re.I), "ONLINE"),
    (re.compile(r"^(?:POS|point\s+of\s+sale)$", re.I), "POS"),
    (re.compile(r"^FRAUD$", re.I), "FRAUD"),
    (re.compile(r"^LEGIT$", re.I), "LEGIT"),
    (re.compile(r"^(?:a\s+)?students?(?:\s+customers?)?$", re.I), "STUDENT"),
    (re.compile(r"^(?:a\s+)?salaried(?:\s+customers?)?$", re.I), "SALARIED"),
    (re.compile(r"^(?:a\s+)?business(?:es)?(?:\s+customers?)?$", re.I), "BUSINESS"),
    (re.compile(r"^(?:an?\s+)?elderly(?:\s+customers?)?$", re.I), "ELDERLY"),
    (re.compile(r"^(?:an?\s+)?expat[\s_]+famil(?:y|ies)(?:\s+customers?)?$", re.I), "EXPAT_FAMILY"),
    (re.compile(r"^(?:a\s+)?general(?:\s+customers?)?$", re.I), "GENERAL"),
    (re.compile(r"^(?:aged\s+)?18\s*(?:-|to)\s*25$", re.I), "18-25"),
    (re.compile(r"^(?:aged\s+)?26\s*(?:-|to)\s*35$", re.I), "26-35"),
    (re.compile(r"^(?:aged\s+)?36\s*(?:-|to)\s*45$", re.I), "36-45"),
    (re.compile(r"^(?:aged\s+)?46\s*(?:-|to)\s*59$", re.I), "46-59"),
    (re.compile(r"^(?:aged\s+60\s+or\s+more|60\+)$", re.I), "60+"),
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

_UNIT_WORDS = (
    r"(?:%|percent|taka|minutes?|mins?|times?|days?|hours?|points?|devices?|agents?|"
    r"accounts?|senders?|payers?|customers?|people|payments?|transfers?|bills?|logins?|transactions?)"
)


def _parse_literal(raw: str, quotes: list[str]) -> Any:
    s = raw.strip().rstrip(".,;")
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
    m_int = re.fullmatch(rf"(-?\d+)\s*(?:{_UNIT_WORDS})?", s, re.I)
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
    s = s.lstrip(":").strip()
    # Protect "aged 60 or more" from being split on "or"
    s_prot = re.sub(r"\baged\s+60\s+or\s+more\b", "__AGE60PLUS__", s, flags=re.I)
    parts = [p.strip() for p in re.split(r"\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+", s_prot) if p.strip()]
    restored = [p.replace("__AGE60PLUS__", "aged 60 or more") for p in parts]
    return [_parse_literal(p, quotes) for p in restored]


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
    s_low = s.lower()
    s_no_paren = re.sub(r"\([^)]*\)", "", s_low)
    s_no_paren = re.sub(r"\s+", " ", s_no_paren).strip()

    # Reject explicitly unknown concepts immediately
    if re.search(r"\b(?:risk\s+score|fraud\s+score|credit\s+score|trust\s+score|velocity\s+score|score|rating|tier)\b", s_no_paren):
        return "__unknown__"

    # --- Specific Event fields & Built-in facts ---
    if re.search(r"\b(?:event\s+type|type\s+of\s+(?:this\s+)?event)\b", s_no_paren):
        return "event.type"
    if re.search(r"\b(?:first[\s_]+seen\s+date|date\s+(?:this\s+)?customer\s+first\s+paid)\b", s_no_paren):
        return "event.counterparty.first_seen"
    if re.search(r"\b(?:how\s+many\s+days\s+ago|days\s+since)\b.*\bfirst\s+paid\b|\bdays\s+since\s+first\s+pay", s_no_paren):
        return "counterparty.first_seen_days"

    if re.search(r"\b(?:available\s+balance|could\s+still\s+spend|account\s+balance)\b", s_no_paren):
        return "account.balance"
    if re.search(r"\b(?:dhaka\s+hour|hour\s+in\s+dhaka|hour\s+a\s+clock\s+in\s+dhaka|transaction\s+hour|hour\s+when\s+the\s+event)\b", s_no_paren):
        return "txn.hour"
    if re.search(
        r"\b(?:whether\s+geo\s+is\s+(?:exactly\s+)?(?:the\s+)?customer(?:'s)?\s+home\s+(?:geo|city|district)"
        r"|home\s+(?:city|district|geo)\b.*\b(?:is|matches|same)"
        r"|(?:current\s+)?(?:place|city|district|geo)\s+is\s+(?:the\s+)?customer(?:'s)?\s+home\s+(?:city|district|geo))\b",
        s_no_paren,
    ):
        return "txn.geo_is_home"
    if re.search(r"\b(?:percentage\s+of\s+(?:the\s+)?(?:customer's\s+)?average\s+monthly|pct\s+of\s+monthly)\b", s_no_paren):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"\b(?:payee\s+is\s+new|never\s+paid\s+(?:this\s+payee\s+)?before)\b", s_no_paren) and not re.search(r"\b\d+\s+minutes?\b", s_no_paren):
        return "counterparty.is_new"
    if re.search(r"\bconfirmed\b.*\bfraud(?:ster)?\b", s_no_paren):
        return "counterparty.confirmed_fraud"
    if re.search(
        r"\b(?:minutes|mins)\b.*\b(?:added\s+(?:this\s+)?payee|beneficiary)\b"
        r"|\bsince\b.*\badded\s+(?:this\s+)?payee\s+as\s+a\s+beneficiary\b"
        r"|\bpayee\s+was\s+added\s+as\s+a\s+beneficiary\b",
        s_no_paren,
    ):
        return "counterparty.mins_since_beneficiary_add"

    # Latest-value features (4)
    if re.search(r"\bmemo\b", s_no_paren) and re.search(r"\b(?:latest|last)\b", s_no_paren):
        if re.search(r"\b(?:outgoing|cash[\s-]*out)\b", s_no_paren):
            return "f.last_out_memo"
        if re.search(r"\btransfer", s_no_paren):
            return "f.last_memo"
        return "f.last_out_memo"
    if re.search(r"\b(?:latest|last)\b.*\b(?:password\s+reset\s+method|reset\s+method|method\s+of\s+the\s+latest\s+earlier\s+event\s+among\s+the\s+password\s+resets)\b", s_no_paren):
        return "f.last_reset_method"
    if re.search(r"\b(?:new\s+device(?:\s+id)?\s+of\s+the\s+latest|latest.*device\s+change.*new\s+device)\b", s_no_paren):
        return "f.new_device"
    if re.search(r"\bdevice\s+(?:after|from)\s+(?:the\s+)?(?:latest|last)\s+(?:device\s+)?change\b", s_no_paren):
        return "f.new_device"

    # Minutes-since features (6) — check failed login BEFORE generic login!
    if re.search(r"\bsim(?:\s+card)?\s+(?:was\s+)?swap(?:ped)?\b|\b(?:minutes|mins|latest|last)\b.*\bsim\s+swap\b", s_no_paren):
        return "f.mins_since_sim_swap"
    if re.search(r"\bdevice\s+(?:change|was\s+changed)\b|\b(?:minutes|mins|latest|last)\b.*\bdevice\s+change\b", s_no_paren):
        return "f.mins_since_device_change"
    if re.search(
        r"\b(?:minutes?|mins?)\s+since\b.*\bpassword\s+reset\b"
        r"|\b(?:latest|last)\b.*\bpassword\s+reset\b"
        r"|\bpassword\s+reset\s+(?:was|occurred|happened)\b",
        s_no_paren,
    ):
        return "f.mins_since_reset"
    if re.search(
        r"\b(?:failed\s+(?:to\s+)?log\s*in|failed\s+login)\b"
        r"|\b(?:minutes|mins|latest|last)\b.*\blogin\b.*\b(?:success\s+(?:equals|is)\s+false|failed)\b",
        s_no_paren,
    ) and not re.search(r"\b\d+\s+minutes?\b", s_no_paren):
        return "f.mins_since_fail"
    if re.search(r"\b(?:successful\s+login|(?:minutes|mins|latest|last)\b.*\blogin|login\s+(?:was|occurred|happened))\b", s_no_paren) and not re.search(r"\b\d+\s+minutes?\b", s_no_paren):
        return "f.mins_since_login"
    if re.search(r"\b(?:minutes|mins|latest|last)\b.*\b(?:outgoing\s+payment|last\s+outgoing)\b|\boutgoing\s+payment\s+(?:was|occurred|happened)\b", s_no_paren) and not re.search(r"\b\d+\s+minutes?\b", s_no_paren):
        return "f.mins_since_out"

    # Windowed features: extract explicit window in minutes
    m_win = re.search(r"\b(\d+)\s+minutes?\b", s_no_paren)
    win = int(m_win.group(1)) if m_win else None
    inc = bool(
        re.search(
            r"\b(?:including\s+(?:this|the\s+current)\s+event|also\s+counts?|current\s+event\s+also\s+counted|with\s+this\s+event\s+included)\b",
            s_no_paren,
        )
    )

    if win is not None:
        # Device checks FIRST (to avoid cash-outs / transfers / failed-logins intercepting device features)
        # Device big transfers/cashouts >= 10000
        if (
            "device" in s_no_paren
            and re.search(r"\b(?:10000|large|big)\b", s_no_paren)
            and re.search(r"\b(?:transfers?|cash[\s-]*outs?)\b", s_no_paren)
        ):
            return "f.dev_big_60m" if (win == 60 and not inc) else "__unknown__"
        # Device failed logins
        if "device" in s_no_paren and re.search(r"\bfail(?:ed)?\b.*\blog\s*in", s_no_paren):
            return "f.dev_fail_30m" if (win == 30 and not inc) else "__unknown__"
        # Device different people/customers/users (counted entity is customers/people)
        if re.search(r"\bsame\s+device\b|\bdevice\b", s_no_paren) and re.search(
            r"\b(?:different|distinct)\s+(?:values\s+of\s+)?(?:event\.customer\.id|customer|people|person|user)",
            s_no_paren,
        ):
            return "f.dev_people_60m" if (win == 60 and not inc) else "__unknown__"
        # Customer different devices (counted entity is devices)
        if "customer" in s_no_paren and re.search(
            r"\b(?:different|distinct)\s+(?:values\s+of\s+)?(?:event\.device_id|device)",
            s_no_paren,
        ):
            return "f.devices_60m" if (win == 60 and not inc) else "__unknown__"
        # Different/distinct agents
        if re.search(r"\b(?:different|distinct)\b.*\bagent", s_no_paren):
            return "f.agents_90m" if (win == 90 and inc) else "__unknown__"
        # Bill payments count
        if re.search(r"\bbill\s+payments?\b", s_no_paren) and "outgoing" not in s_no_paren:
            if re.search(r"\b(?:number|count|how\s+many|paid)\b", s_no_paren):
                return "f.bills_20m" if (win == 20 and not inc) else "__unknown__"
            return "__unknown__"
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
        if re.search(r"\bcash[\s-]*outs?\b", s_no_paren) and "outgoing" not in s_no_paren and "device" not in s_no_paren:
            if "customer" in s_no_paren:
                return "f.cash_count_60m" if (win == 60 and not inc) else "__unknown__"
            if "account" in s_no_paren:
                return "f.cashouts_10m" if (win == 10 and not inc) else "__unknown__"
            return "__unknown__"
        # Different/distinct senders/payers/accounts to same payee/counterparty
        if re.search(r"\b(?:different|distinct)\b.*\b(?:account|sender|payer)", s_no_paren) and re.search(r"\b(?:payee|counterparty)\b", s_no_paren):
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
        if re.search(r"\b(?:sum|total\s+amount)\b.*\b(?:transfers?\s+(?:or|and)\s+logins?|logins?\s+(?:or|and)\s+transfers?)\b", s_no_paren):
            return "f.cust_amt_60m" if (win == 60 and not inc) else "__unknown__"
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
        if re.search(r"\b(?:sum|total\s+amount)\b.*\btransfers?\b.*\b(?:never\s+paid|first[\s_]*seen|new\s+payee)", s_no_paren):
            return "f.out_new_sum_90m" if (win == 90 and not inc) else "__unknown__"
        # Largest transfer
        if re.search(r"\b(?:largest|max(?:imum)?)\b.*\btransfer", s_no_paren):
            return "f.tr_max_60m" if (win == 60 and not inc) else "__unknown__"
        # Outgoing payments sum
        if re.search(r"\b(?:sum|total\s+amount)\b", s_no_paren) and "outgoing payment" in s_no_paren:
            if inc:
                return "f.out_sum_30m_inc" if win == 30 else "__unknown__"
            if win in _EXACT_FEATURE_WINDOW_TABLE["f.out_sum"]:
                return f"f.out_sum_{win}m"
            return "__unknown__"
        # Outgoing payments count (must explicitly be count/number/made/sent, NOT largest/average/etc.)
        if "outgoing payment" in s_no_paren and re.search(r"\b(?:number|count|how\s+many|made|sent|had)\b", s_no_paren):
            if inc:
                return "__unknown__"
            if win == 60:
                return "f.out_cnt_60m"
            if win in _EXACT_FEATURE_WINDOW_TABLE["f.out_count"]:
                return f"f.out_count_{win}m"
            return "__unknown__"
        return "__unknown__"

    # --- Event fields exact phrases (guarded against possessive "<entity>'s <unknown>") ---
    event_field_patterns: list[tuple[re.Pattern[str], str]] = [
        (re.compile(r"\b(?:customer(?:'s)?\s+)?account\s+age(?:\s+in\s+days)?\b|\bdays\s+since\s+the\s+account\s+was\s+opened\b|\baccount\s+was\s+opened\b|\baccount\s+opened\b"), "event.customer.account_age_days"),
        (re.compile(r"\bdays\s+since\s+(?:the\s+)?customer(?:'s)?\s+last\s+activity\b|\bdays\s+since\s+(?:the\s+)?customer\s+was\s+last\s+active\b|\blast\s+active\s+days\b|\blast\s+activity\b|\bwas\s+last\s+active\b"), "event.customer.last_active_days"),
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
        (re.compile(r"^(?:the\s+)?merchant(?:\s+id|'s\s+id|\s+of\s+this\s+card\s+payment)?$"), "event.merchant.id"),
        (re.compile(r"\bentry\s+mode\b|\bhow\s+the\s+card\s+was\s+used\b"), "event.entry_mode"),
        (re.compile(r"^(?:the\s+)?card(?:\s+id|\s+used(?:\s+for\s+this\s+payment)?)?$"), "event.card_id"),
        (re.compile(r"\bbiller\s+category\b|\bkind\s+of\s+bill\b"), "event.biller_category"),
        (re.compile(r"^(?:the\s+)?(?:mfs\s+)?agent(?:\s+id|\s+who\s+paid\s+the\s+cash\s+out)?$"), "event.agent_id"),
        (re.compile(r"\bsource\s+country\b|\bwhere\s+the\s+remittance\s+came\s+from\b|\bremittance\s+came\s+from\b"), "event.source_country"),
        (re.compile(r"\bwho\s+paid\s+the\s+salary\b|\bsalary\s+source\b"), "event.source"),
        (re.compile(r"\bold\s+device(?:\s+id)?\b|\bdevice\s+before\s+the\s+change\b"), "event.old_device_id"),
        (re.compile(r"\bnew\s+device(?:\s+id)?\b|\bdevice\s+after\s+the\s+change\b"), "event.new_device_id"),
        (re.compile(r"^(?:the\s+)?device(?:\s+id|\s+used(?:\s+for\s+this\s+\w+)?)?$"), "event.device_id"),
        (re.compile(r"\b(?:transfer\s+)?rail\b"), "event.rail"),
        (re.compile(r"^(?:the\s+)?(?:(?:event|customer's|transfer|cash-out)\s+)?memo(?:\s+on\s+this\s+\w+)?$"), "event.memo"),
        (re.compile(r"^(?:the\s+)?(?:(?:city|district|place|geo)(?:\s+or\s+(?:city|district|place|geo))?(?:\s+where\s+this\s+event\s+was\s+made)?|where\s+this\s+event\s+was\s+made)$"), "event.geo"),
        (re.compile(r"\bpassword\s+reset\s+method\b|\bhow\s+the\s+password\s+was\s+reset\b|\breset\s+method\b"), "event.method"),
        (re.compile(r"\bwhether\s+the\s+login\s+(?:worked|succeeded)\b|\blogin\s+success\b"), "event.success"),
        (re.compile(r"\bref(?:erence)?\s+seq\b"), "event.ref_seq"),
        (re.compile(r"\banalyst\s+verdict\b|\bverdict\b"), "event.verdict"),
        (re.compile(r"^(?:the\s+)?(?:customer's\s+(?:own\s+)?)?account(?:\s+id|\s+at\s+the\s+bank)?$"), "event.account_id"),
        (re.compile(r"^(?:the\s+)?(?:(?:event|transaction|payment|transfer|cash-out|card\s+payment|bill\s+payment)\s+)?amount(?:\s+in\s+taka)?$"), "event.amount"),
    ]
    for pat, kw in event_field_patterns:
        if pat.search(s_no_paren):
            return kw

    return "__unknown__"


def _disambiguate_shorthand(lhs: str, fact: str, rhs_val: Any) -> str:
    """Resolve shorthand subjects like 'it' or 'the customer' using typed enum target values."""
    if fact != "__unknown__" and fact != "event.customer.id":
        return fact
    lhs_low = lhs.strip().lower()
    sample_strs: list[str] = []
    if isinstance(rhs_val, str):
        sample_strs = [rhs_val]
    elif isinstance(rhs_val, list):
        sample_strs = [x for x in rhs_val if isinstance(x, str)]
    if not sample_strs:
        return fact
    if all(x in EVENT_TYPES for x in sample_strs) and lhs_low in {"it", "this", "this event", "the event"}:
        return "event.type"
    if all(x in SEGMENTS for x in sample_strs) and "customer" in lhs_low:
        return "event.customer.segment"
    if all(x in AGE_BANDS for x in sample_strs) and "customer" in lhs_low:
        return "event.customer.age_band"
    if all(x in RAILS for x in sample_strs) and lhs_low in {"it", "this", "the transfer", "transfer", "the rail", "rail"}:
        return "event.rail"
    if all(x in ENTRY_MODES for x in sample_strs) and lhs_low in {"it", "the card payment", "card payment", "entry mode"}:
        return "event.entry_mode"
    return fact


# ---------------------------------------------------------------------------
# Leaf parser
# ---------------------------------------------------------------------------

def _parse_numeric_comparison(op_phrase: str) -> tuple[str, int] | None:
    s = op_phrase.strip()
    m = re.fullmatch(rf"(-?\d+)\s*(?:{_UNIT_WORDS})?\s+or\s+more", s, re.I)
    if m:
        return ("gte", int(m.group(1)))
    m = re.fullmatch(rf"at\s+least\s+(-?\d+)\s*(?:{_UNIT_WORDS})?", s, re.I)
    if m:
        return ("gte", int(m.group(1)))
    m = re.fullmatch(rf"(-?\d+)\s*(?:{_UNIT_WORDS})?\s+or\s+less", s, re.I)
    if m:
        return ("lte", int(m.group(1)))
    m = re.fullmatch(rf"(?:no\s+more\s+than|at\s+most)\s+(-?\d+)\s*(?:{_UNIT_WORDS})?", s, re.I)
    if m:
        return ("lte", int(m.group(1)))
    m = re.fullmatch(rf"more\s+than\s+(-?\d+)\s*(?:{_UNIT_WORDS})?", s, re.I)
    if m:
        return ("gt", int(m.group(1)))
    m = re.fullmatch(rf"less\s+than\s+(-?\d+)\s*(?:{_UNIT_WORDS})?", s, re.I)
    if m:
        return ("lt", int(m.group(1)))
    return None


def _parse_leaf(clause: str, quotes: list[str]) -> ConditionLeaf:
    s = re.sub(r"\s+", " ", clause.strip().rstrip(".,;"))

    # 1. Idiomatic verbal forms from §1.7, §2 & Night 0
    if re.fullmatch(r"(?:it(?:'s|\s+is)\s+a\s+transfer\s+to\s+a\s+payee\s+(?:they|this\s+customer)\s+(?:has|have)\s+never\s+paid\s+before|the\s+payee\s+is\s+new)", s, re.I):
        return ConditionLeaf(fact="counterparty.is_new", op="eq", value=True)

    if re.fullmatch(r"(?:the\s+)?(?:bank(?:'s)?\s+analysts\s+have\s+)?confirmed\s+(?:this\s+)?payee\s+as\s+(?:a\s+)?fraudster", s, re.I):
        return ConditionLeaf(fact="counterparty.confirmed_fraud", op="eq", value=True)

    if re.fullmatch(r"(?:the\s+)?login\s+succeeded", s, re.I):
        return ConditionLeaf(fact="event.success", op="eq", value=True)

    if re.fullmatch(r"(?:the\s+)?login\s+failed", s, re.I):
        return ConditionLeaf(fact="event.success", op="eq", value=False)

    m_reset_via = re.fullmatch(
        r"(?:the\s+)?password\s+was\s+reset\s+(?:using|via|with|by)\s+(.+)",
        s,
        re.I,
    )
    if m_reset_via:
        return ConditionLeaf(
            fact="event.method", op="eq", value=_parse_literal(m_reset_via.group(1), quotes)
        )

    m_remit_from = re.fullmatch(r"(?:the\s+)?remittance\s+(?:came\s+from|is\s+from)\s+(.+)", s, re.I)
    if m_remit_from:
        return ConditionLeaf(
            fact="event.source_country",
            op="eq",
            value=_parse_literal(m_remit_from.group(1), quotes),
        )

    m_entry_mode_pred = re.fullmatch(
        r"(?:the\s+)?(?:card\s+payment|card\s+transaction|payment|card)\s+"
        r"(?:(?:was|is)\s+)?(?:made|used|done|processed|paid)\s+"
        r"(online|at\s+a?\s*point\s+of\s+sale|at\s+pos|in\s+person)",
        s,
        re.I,
    )
    if m_entry_mode_pred:
        mode = "ONLINE" if "online" in m_entry_mode_pred.group(1).lower() else "POS"
        return ConditionLeaf(fact="event.entry_mode", op="eq", value=mode)

    m_first_paid = re.fullmatch(
        r"(?:the\s+)?customer\s+first\s+paid\s+(?:this\s+|the\s+|that\s+)?payee\s+(.+?)\s+days?\s+ago",
        s,
        re.I,
    )
    if m_first_paid:
        cmp_res = _parse_numeric_comparison(m_first_paid.group(1))
        if cmp_res:
            return ConditionLeaf(fact="counterparty.first_seen_days", op=cmp_res[0], value=cmp_res[1])

    m_rail = re.fullmatch(r"(?:the\s+transfer\s+is\s+|it\s+is\s+)?sent\s+(?:by|via|over)\s+(.+)", s, re.I)
    if m_rail:
        return ConditionLeaf(fact="event.rail", op="eq", value=_parse_literal(m_rail.group(1), quotes))

    # e.g. "the customer's SIM was swapped 60 minutes ago or less" / "the payee was added as a beneficiary 30 minutes ago or less"
    m_ago_split = re.match(
        r"(.+?(?:\s+(?:was(?:\s+(?:swapped|changed|reset|added(?:\s+as\s+a\s+beneficiary)?))?|occurred|happened)))\s+(.+?)\s+minutes\s+ago(?:\s+(or\s+(?:less|more)))?$",
        s,
        re.I,
    )
    if m_ago_split:
        subj, num_part, tail = m_ago_split.group(1), m_ago_split.group(2), m_ago_split.group(3)
        fact = _match_fact_subject(subj)
        cmp_phrase = f"{num_part} {tail}" if tail else num_part
        cmp_res = _parse_numeric_comparison(cmp_phrase)
        if cmp_res:
            return ConditionLeaf(fact=fact, op=cmp_res[0], value=cmp_res[1])

    # e.g. "the customer has failed to log in 2 or more times in the 45 minutes before this event"
    m_verb_cnt = re.fullmatch(
        r"(.+?)\s+(?:(?:has|have)\s+(?:had\s+|already\s+)?|already\s+|had\s+)?(?:failed\s+to\s+log\s+in|made|sent|paid|had)\s+(.+?)\s+(?:times?|outgoing\s+payments?(?:\s*\([^)]*\))?|small\s+card\s+payments?|card\s+payments?|bill\s+payments?|MFS\s+cash[\s-]*outs?)\s+(in\s+the\s+\d+\s+minutes?\s+before\s+.+)",
        s,
        re.I,
    )
    if m_verb_cnt:
        cmp_res = _parse_numeric_comparison(m_verb_cnt.group(2))
        if cmp_res:
            fact = _match_fact_subject(m_verb_cnt.group(0))
            return ConditionLeaf(fact=fact, op=cmp_res[0], value=cmp_res[1])

    # 2. Special operators with list payloads
    m_missing = re.fullmatch(r"(.+?)\s+is\s+missing\s+or\s+null", s, re.I)
    if m_missing:
        return ConditionLeaf(fact=_match_fact_subject(m_missing.group(1)), op="is_missing", value=None)

    m_contains = re.fullmatch(r"(.+?)\s+contains\s+any\s+of\s+(?:these(?:\s*,\s*ignoring\s+case)?\s*:?|an\s+empty\s+list\b.*)\s*(.*)", s, re.I)
    if m_contains:
        fact = _match_fact_subject(m_contains.group(1))
        raw_list = "empty list" if "empty list" in s[m_contains.start(1) :].lower() else m_contains.group(2)
        return ConditionLeaf(fact=fact, op="contains_any", value=_parse_list_values(raw_list, quotes))

    m_in = re.fullmatch(r"(.+?)\s+is\s+one\s+of(?:\s+these)?\s*:?\s*(.*)", s, re.I)
    if m_in:
        lhs = m_in.group(1)
        vals = _parse_list_values(m_in.group(2), quotes)
        fact = _disambiguate_shorthand(lhs, _match_fact_subject(lhs), vals)
        return ConditionLeaf(fact=fact, op="in", value=vals)

    m_not_in = re.fullmatch(r"(.+?)\s+is\s+none\s+of(?:\s+these)?\s*:?\s*(.*)", s, re.I)
    if m_not_in:
        lhs = m_not_in.group(1)
        vals = _parse_list_values(m_not_in.group(2), quotes)
        fact = _disambiguate_shorthand(lhs, _match_fact_subject(lhs), vals)
        return ConditionLeaf(fact=fact, op="not_in", value=vals)

    # 3. Binary comparison operators
    m_neq = re.fullmatch(r"(.+?)\s+(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than)\s+(.+)", s, re.I)
    if m_neq:
        lhs = m_neq.group(1)
        val = _parse_literal(m_neq.group(2), quotes)
        fact = _disambiguate_shorthand(lhs, _match_fact_subject(lhs), val)
        return ConditionLeaf(fact=fact, op="neq", value=val)

    m_eq = re.fullmatch(r"(.+?)\s+(?:equals|is\s+equal\s+to)\s+(.+)", s, re.I)
    if m_eq:
        lhs = m_eq.group(1)
        val = _parse_literal(m_eq.group(2), quotes)
        fact = _disambiguate_shorthand(lhs, _match_fact_subject(lhs), val)
        return ConditionLeaf(fact=fact, op="eq", value=val)

    # "the account was opened 30 days or less ago" / "last activity was more than 180 days ago"
    m_days_ago = re.fullmatch(
        r"(.+?)\s+(was\s+opened|was\s+last\s+active|last\s+activity\s+was)\s+(.+?)\s+ago",
        s,
        re.I,
    )
    if m_days_ago and re.search(r"\bdays?\b", m_days_ago.group(3), re.I):
        phrase = re.sub(r"\bdays?\b", " ", m_days_ago.group(3), flags=re.I)
        cmp_res = _parse_numeric_comparison(re.sub(r"\s+", " ", phrase).strip())
        if cmp_res:
            fact = (
                "event.customer.account_age_days"
                if "opened" in m_days_ago.group(2).lower()
                else "event.customer.last_active_days"
            )
            return ConditionLeaf(fact=fact, op=cmp_res[0], value=cmp_res[1])

    m_days_old = re.fullmatch(r"(.+?)\s+is\s+(.+?)\s+old", s, re.I)
    if m_days_old and re.search(r"\bdays?\b", m_days_old.group(2), re.I):
        phrase = re.sub(r"\bdays?\b", " ", m_days_old.group(2), flags=re.I)
        cmp_res = _parse_numeric_comparison(re.sub(r"\s+", " ", phrase).strip())
        if cmp_res:
            return ConditionLeaf(fact="event.customer.account_age_days", op=cmp_res[0], value=cmp_res[1])

    # Generic "... is <RHS>"
    is_positions = [m.start() for m in re.finditer(r"\s+is\s+", s, re.I)]
    for pos in reversed(is_positions):
        lhs = s[:pos].strip()
        rhs = s[pos + 4 :].strip()
        if _match_fact_subject(lhs) == "event.geo" and re.fullmatch(r"(?:the\s+)?customer(?:'s)?\s+home\s+(?:city|district|geo)", rhs, re.I):
            return ConditionLeaf(fact="txn.geo_is_home", op="eq", value=True)
        cmp_res = _parse_numeric_comparison(rhs)
        if cmp_res:
            return ConditionLeaf(fact=_match_fact_subject(lhs), op=cmp_res[0], value=cmp_res[1])
        lit_val = _parse_literal(rhs, quotes)
        fact = _disambiguate_shorthand(lhs, _match_fact_subject(lhs), lit_val)
        if fact != "__unknown__" or pos == is_positions[0]:
            return ConditionLeaf(fact=fact, op="eq", value=lit_val)

    # Never reject a ruleset over one unparsable leaf. The Rule Language says an
    # undefined concept reads as a missing fact (always false), and a 422 would
    # also discard every other rule in the ruleset.
    return ConditionLeaf(fact="__unknown__", op="eq", value=None)


# ---------------------------------------------------------------------------
# Recursive-descent combinator parser
# ---------------------------------------------------------------------------

_SPOKEN_LIST_START_RE = re.compile(
    r"^(?:all\s+of\s+these|any\s+one\s+of\s+these|any\s+of\s+these|at\s+least\s+one\s+of\s+these|"
    r"(?:two|three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:things|conditions)(?:\s+(?:come\s+together|are\s+true|apply))?)\s*:",
    re.I,
)

_CLAUSE_VERB_RE = re.compile(
    r"(?:\b(?:is|was|equals|has|have|contains|occurred|happened|sent|paid|made|failed|confirmed|both|either|all\s+of|any\s+(?:one\s+)?of)\b"
    r"|\b(?:more\s+than|less\s+than|at\s+least|no\s+more\s+than|at\s+most|or\s+more|or\s+less|minutes?\s+ago)\b)",
    re.I,
)

_PHRASE_OR_FOLLOWING_RE = re.compile(
    r"^(?:more(?!\s+than)|less(?!\s+than)|null|district|logins|transfers|mfs\s+cash[\s-]*outs?|bill\s+payments?)\b",
    re.I,
)


def _looks_like_list_item(segment: str) -> bool:
    s = segment.strip()
    if not s:
        return True
    if re.fullmatch(r"(?:aged\s+60\s+or\s+more|60\+)", s, re.I):
        return True
    return not bool(_CLAUSE_VERB_RE.search(s))


def _scan_next_sep(text: str, start: int) -> int:
    """Find next comma or space-and/or outside parens for checking if a segment looks like a list item."""
    depth = 0
    for j in range(start, len(text)):
        c = text[j]
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and c == ",":
            return j
    return len(text)


def _split_top_level(text: str, sep_kind: str) -> list[str]:
    """Split text at top-level 'and'/'or'/'list' respecting parens, spoken lists, value lists, and 'both..and'/'either..or'."""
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

        # If a spoken-list block starts inside a parent conjunction/disjunction (not at idx 0),
        # e.g. "A, and any one of these: B, C", keep the spoken-list block intact to the end!
        if sep_kind in ("and", "or") and i > 0 and _SPOKEN_LIST_START_RE.match(rest):
            break

        is_word_start = i == 0 or not text[i - 1].isalnum()
        if is_word_start and re.match(r"^both\b", rest, re.I):
            both_depth += 1
            i += 4
            continue
        if is_word_start and re.match(r"^either\b", rest, re.I):
            either_depth += 1
            i += 6
            continue

        if re.match(r"^(?:is\s+one\s+of|is\s+none\s+of|contains\s+any\s+of)\b", rest, re.I):
            in_value_list = True

        if in_value_list:
            m_vsep = re.match(r"^(?:\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)", rest, re.I)
            if m_vsep:
                after_start = i + m_vsep.end()
                after = text[after_start:]
                if re.match(r"^ignoring\s+case\b", after, re.I):
                    i += m_vsep.end()
                    continue
                next_comma = _scan_next_sep(text, after_start)
                next_seg = text[after_start:next_comma]
                # Stay in value list if next segment looks like a literal/enum item
                if _looks_like_list_item(next_seg) and not re.match(r"^(?:both|either|it\s+is\s+not|all\s+of|any\s+one\s+of)\b", next_seg.strip(), re.I):
                    i += m_vsep.end()
                    continue
                in_value_list = False
                # Fall through to handle this separator at top level!

        if both_depth == 0 and either_depth == 0:
            if sep_kind == "and":
                m = re.match(r"^(?:\s*,\s*and(?:\s+on\s+top\s+of\s+both\s+of\s+those)?\s+|\s+and(?:\s+on\s+top\s+of\s+both\s+of\s+those)?\s+)", rest, re.I)
                if m:
                    after = text[i + m.end() :]
                    if not re.match(r"^(?:ignoring\s+case|which\s+is\s+(?:always\s+true|never\s+true))\b", after, re.I):
                        parts.append(text[last:i].strip())
                        i += m.end()
                        last = i
                        continue
            elif sep_kind == "or":
                m = re.match(r"^(?:\s*,\s*or\s+|\s+or\s+)", rest, re.I)
                if m:
                    after = text[i + m.end() :]
                    if not _PHRASE_OR_FOLLOWING_RE.match(after) and not re.match(r"^(?:ignoring\s+case|which\s+is\s+(?:always\s+true|never\s+true))\b", after, re.I):
                        parts.append(text[last:i].strip())
                        i += m.end()
                        last = i
                        continue
            elif sep_kind == "list":
                m = re.match(r"^(?:\s*,\s*(?:and|or)\s+|\s+(?:and|or)\s+|\s*,\s*|\s*;\s*)", rest, re.I)
                if m:
                    after = text[i + m.end() :]
                    is_phrase_or = bool(re.match(r"^(?:\s+or\b)", m.group(0), re.I) and _PHRASE_OR_FOLLOWING_RE.match(after))
                    if not is_phrase_or and not re.match(r"^(?:ignoring\s+case|which\s+is\s+(?:always\s+true|never\s+true))\b", after, re.I):
                        parts.append(text[last:i].strip())
                        i += m.end()
                        last = i
                        continue
        else:
            if both_depth > 0 and re.match(r"^(?:\s*,\s*|\s+)and\b", rest, re.I):
                both_depth -= 1
                m_close = re.match(r"^(?:\s*,\s*|\s+)and\b", rest, re.I)
                i += m_close.end()
                continue
            if either_depth > 0 and re.match(r"^(?:\s*,\s*|\s+)or\b", rest, re.I):
                after_or = re.sub(r"^(?:\s*,\s*|\s+)or\s*", "", rest, flags=re.I)
                if not _PHRASE_OR_FOLLOWING_RE.match(after_or):
                    either_depth -= 1
                    m_close = re.match(r"^(?:\s*,\s*|\s+)or\b", rest, re.I)
                    i += m_close.end()
                    continue

        i += 1

    tail = text[last:].strip()
    if tail:
        parts.append(tail)

    # Support Oxford-comma items before final ", and " / ", or " in flat conjunctions/disjunctions
    if sep_kind in ("and", "or") and len(parts) > 1:
        expanded: list[str] = []
        for idx, p in enumerate(parts):
            if idx < len(parts) - 1 and "," in p and not _SPOKEN_LIST_START_RE.match(p):
                sub = _split_top_level(p, "list") if not re.search(r"^(?:both|either|it\s+is\s+not)\b", p, re.I) else [p]
                expanded.extend(sub)
            else:
                expanded.append(p)
        return [x for x in expanded if x]

    return [p for p in parts if p]


def _find_top_level_keyword(text: str, kw: str) -> int | None:
    """Find the first top-level occurrence of ', and'/'and' or ', or'/'or' respecting nested both/either, value lists, and parens."""
    paren_depth = 0
    both_depth = 0
    either_depth = 0
    in_value_list = False
    i = 0
    n = len(text)
    pat = re.compile(rf"^(?:\s*,\s*|\s+){kw}\b", re.I)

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
        is_word_start = i == 0 or not text[i - 1].isalnum()
        if is_word_start and re.match(r"^both\b", rest, re.I):
            both_depth += 1
            i += 4
            continue
        if is_word_start and re.match(r"^either\b", rest, re.I):
            either_depth += 1
            i += 6
            continue
        if re.match(r"^(?:is\s+one\s+of|is\s+none\s+of|contains\s+any\s+of)\b", rest, re.I):
            in_value_list = True
        if in_value_list:
            m_vsep = re.match(r"^(?:\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)", rest, re.I)
            if m_vsep:
                after_start = i + m_vsep.end()
                next_comma = _scan_next_sep(text, after_start)
                next_seg = text[after_start:next_comma]
                if _looks_like_list_item(next_seg) and not re.match(r"^(?:both|either|it\s+is\s+not|all\s+of|any\s+one\s+of)\b", next_seg.strip(), re.I):
                    i += m_vsep.end()
                    continue
                in_value_list = False
        if both_depth == 0 and either_depth == 0:
            m_kw = pat.match(rest)
            if m_kw:
                after = text[i + m_kw.end() :].lstrip()
                if kw == "or" and _PHRASE_OR_FOLLOWING_RE.match(after):
                    i += 1
                    continue
                return i
        else:
            if both_depth > 0 and re.match(r"^(?:\s*,\s*|\s+)and\b", rest, re.I):
                both_depth -= 1
                i += re.match(r"^(?:\s*,\s*|\s+)and\b", rest, re.I).end()  # type: ignore[union-attr]
                continue
            if either_depth > 0 and re.match(r"^(?:\s*,\s*|\s+)or\b", rest, re.I):
                after_or = re.sub(r"^(?:\s*,\s*|\s+)or\s*", "", rest, flags=re.I)
                if not _PHRASE_OR_FOLLOWING_RE.match(after_or):
                    either_depth -= 1
                    i += re.match(r"^(?:\s*,\s*|\s+)or\b", rest, re.I).end()  # type: ignore[union-attr]
                    continue
        i += 1
    return None


def _parse_condition(text: str, quotes: list[str]) -> ConditionNode:
    s = text.strip().rstrip(".").strip(",").strip()

    # Empty lists of conditions (§1.7)
    if re.fullmatch(
        r"all\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+(?:is|are)\s+met)?(?:\s*,\s*which\s+is\s+always\s+true)?",
        s,
        re.I,
    ):
        return ConditionAll(children=[])
    if re.fullmatch(
        r"any(?:\s+one)?\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+(?:is|are)\s+met)?(?:\s*,\s*which\s+is\s+never\s+true)?",
        s,
        re.I,
    ):
        return ConditionAny(children=[])

    # Top-level flat conjunctions / disjunctions MUST come before 'not' / 'both' / 'either'
    # (unless the entire string is a spoken-list block like "all of these: ..." / "three things: ...").
    if not _SPOKEN_LIST_START_RE.match(s):
        and_parts = _split_top_level(s, "and")
        if len(and_parts) > 1:
            children_flat: list[ConditionNode] = []
            for p in and_parts:
                node = _parse_condition(p, quotes)
                if isinstance(node, ConditionAll) and not re.match(r"^(?:both|all\s+of\s+these|(?:two|three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:things|conditions))\b", p.strip(), re.I) and len(node.children) > 0:
                    children_flat.extend(node.children)
                elif isinstance(node, ConditionAll) and re.match(r"^both\b", p.strip(), re.I):
                    children_flat.extend(node.children)
                else:
                    children_flat.append(node)
            return ConditionAll(children=children_flat)

        or_parts = _split_top_level(s, "or")
        if len(or_parts) > 1:
            children_or_flat: list[ConditionNode] = []
            for p in or_parts:
                node = _parse_condition(p, quotes)
                if isinstance(node, ConditionAny) and not re.match(r"^(?:any|at\s+least)\b", p.strip(), re.I) and len(node.children) > 0:
                    children_or_flat.extend(node.children)
                else:
                    children_or_flat.append(node)
            return ConditionAny(children=children_or_flat)

    # Spoken list blocks
    m_all_list = re.match(
        r"^(?:all\s+of\s+these|(?:two|three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:things|conditions)(?:\s+(?:come\s+together|are\s+true|apply))?)\s*:\s*(.+)$",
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

    # "both A and B" (supports "both A, and B" and chained "both A and B and C")
    m_both = re.match(r"^both\s+(.+)$", s, re.I | re.S)
    if m_both:
        inner = m_both.group(1)
        pos = _find_top_level_keyword(inner, "and")
        if pos is not None:
            left = inner[:pos].strip()
            right = inner[pos:].strip()
            right = re.sub(r"^(?:,\s*)?and(?:\s+on\s+top\s+of\s+both\s+of\s+those)?\s+", "", right, flags=re.I)
            left_node = _parse_condition(left, quotes)
            right_node = _parse_condition(right, quotes)
            children: list[ConditionNode] = [left_node]
            if isinstance(right_node, ConditionAll) and not re.match(r"^(?:both|all\s+of)\b", right, re.I):
                children.extend(right_node.children)
            else:
                children.append(right_node)
            return ConditionAll(children=children)

    # "either A or B" (supports "either A, or B" and chained "either A or B or C")
    m_either = re.match(r"^either\s+(.+)$", s, re.I | re.S)
    if m_either:
        inner = m_either.group(1)
        pos = _find_top_level_keyword(inner, "or")
        if pos is not None:
            left = inner[:pos].strip()
            right = inner[pos:].strip()
            right = re.sub(r"^(?:,\s*)?or\s+", "", right, flags=re.I)
            left_node = _parse_condition(left, quotes)
            right_node = _parse_condition(right, quotes)
            children_or: list[ConditionNode] = [left_node]
            if isinstance(right_node, ConditionAny) and not re.match(r"^(?:either|any)\b", right, re.I):
                children_or.extend(right_node.children)
            else:
                children_or.append(right_node)
            return ConditionAny(children=children_or)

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


def _legacy_compile_rule_text(rule_id: str, priority: int, enabled: bool, text: str) -> CompiledRule:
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


def _convert_nw_condition(node: Any) -> ConditionNode:
    """Convert the cross-checked compiler's dict AST into our typed nodes."""
    if not isinstance(node, dict):
        return ConditionLeaf(fact="__unknown__", op="eq", value=None)
    if "fact" in node:
        fact = node.get("fact")
        if not isinstance(fact, str) or fact == "__unknown__" or fact.startswith("undefined."):
            fact = "__unknown__"
        return ConditionLeaf(
            fact=fact,
            op=node.get("op", "eq"),
            value=node.get("value"),
        )
    if "all" in node:
        children: list[ConditionNode] = []
        for child in node["all"]:
            converted = _convert_nw_condition(child)
            if isinstance(converted, ConditionAll):
                children.extend(converted.children)
            else:
                children.append(converted)
        return ConditionAll(children=children)
    if "any" in node:
        children = []
        for child in node["any"]:
            converted = _convert_nw_condition(child)
            if isinstance(converted, ConditionAny):
                children.extend(converted.children)
            else:
                children.append(converted)
        return ConditionAny(children=children)
    if "not" in node:
        return ConditionNot(child=_convert_nw_condition(node["not"]))
    return ConditionLeaf(fact="__unknown__", op="eq", value=None)


def _compile_from_nw(
    rule_id: str, priority: int, enabled: bool, ast: dict[str, Any]
) -> CompiledRule:
    then = ast.get("then") or {}
    when = _convert_nw_condition(ast.get("when"))
    rule = CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        decision=then.get("decision", "APPROVE"),
        reason=then.get("reason", "NONE"),
        freeze=bool(then.get("freeze", False)),
        stop=bool(ast.get("stop", False)),
        referenced_facts=frozenset(),
    )
    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        decision=rule.decision,
        reason=rule.reason,
        freeze=rule.freeze,
        stop=rule.stop,
        referenced_facts=frozenset(extract_referenced_facts(rule)),
    )


def compile_rule_text(rule_id: str, priority: int, enabled: bool, text: str) -> CompiledRule:
    """Compile one spoken rule. Never raises: an unreadable rule becomes a no-op.

    Primary parser is the cross-checked compiler ported from the teammate version
    (52/52 on the independent paraphrase suite). Its lenient mode turns anything
    undefined into a missing fact, as Rule Language §1.6 item 5 requires. Our
    original parser remains as a fallback for texts the primary cannot structure.
    """
    try:
        ast, _confidence = _nw.compile_text(text, lenient=True)
        return _compile_from_nw(rule_id, priority, enabled, ast)
    except Exception:
        pass

    try:
        return _legacy_compile_rule_text(rule_id, priority, enabled, text)
    except CompilationError:
        pass

    # Last resort: a rule with no outcome words at all is genuinely uncompilable
    # (§1.8 -> 422). A readable outcome with an unreadable condition is NOT: it
    # keeps the ruleset and becomes a rule that never fires.
    if _nw.outcome_of(text) is None:
        raise CompilationError(f"Missing outcome in rule text: {text!r}")

    when = ConditionLeaf(fact="__unknown__", op="eq", value=None)
    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        decision="APPROVE",
        reason="NONE",
        freeze=False,
        stop=False,
        referenced_facts=frozenset(),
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
