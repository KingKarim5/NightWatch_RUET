"""Deterministic compiler: the desk's spoken English -> exact rule.

It relies on the published conventions (Rule Language 1.7):
  * outcome words are fixed (approve/hold/decline, reason phrases, freeze, stop/continue);
  * numbers are digits, open text values are double-quoted;
  * boundaries use a fixed vocabulary ("X or more", "at least X", "more than X", ...);
  * grouping is explicit ("both..and", "either..or", "all of these:", "N things:",
    "it is not the case that").

Strategy: mask quotes, parentheticals, type lists, value lists, comparators and
filler; parse the outcome; parse the boolean skeleton; resolve every leaf.
Every result carries a confidence: "exact" when every piece was recognised
unambiguously, "loose" when a heuristic was used. Anything unrecognised raises
ParseError so the caller can escalate (LLM) instead of silently guessing.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from .keywords import ENUMS, EVENT_TYPES, FEATURES, MONEY_OUT

# ----------------------------------------------------------------------------- errors


class ParseError(Exception):
    pass


class _State:
    def __init__(self) -> None:
        self.quotes: list[str] = []
        self.parens: list[str] = []
        self.typesets: list[tuple] = []
        self.lists: list[tuple[str, list]] = []
        self.loose: list[str] = []      # reasons for reduced confidence
        self.lenient = False

    def mark_loose(self, why: str) -> None:
        self.loose.append(why)


# ----------------------------------------------------------------------------- vocabulary

TYPE_PATTERNS = [
    (r"mfs cash[- ]?outs?|mobile (?:money|financial services) cash[- ]?outs?|cash[- ]?outs?|cashouts?", "MFS_CASHOUT"),
    (r"card payments?|card transactions?|card purchases?|card charges?|card txns?", "CARD_TXN"),
    (r"bill payments?|bill pays?|bills? paid|bills?", "BILL_PAY"),
    (r"(?:money )?transfers?", "TRANSFER"),
    (r"log-?in attempts?|logins?|log-?ins?|sign-?ins?", "LOGIN"),
]
_TYPE_ALT = "|".join(f"(?:{p})" for p, _ in TYPE_PATTERNS)
_TYPE_ITEM = rf"(?:(?:an?|the)\s+)?(?:{_TYPE_ALT})"
ONEOF_TYPES_RE = re.compile(
    rf"(?P<pre>\b(?:is|was)\s+(?:not one of|none of|not any of|one of|any of|among)(?: these| the following)?\s*:?\s*)"
    rf"(?P<items>{_TYPE_ITEM}(?:\s*,\s*(?:(?:or|and)\s+)?{_TYPE_ITEM})*)\b(?!\s*(?:of|from|by|to|in)\b)")
TYPE_LIST_RE = re.compile(
    rf"\b{_TYPE_ITEM}(?:\s*,\s*{_TYPE_ITEM})*\s*,?\s*(?:or|and)\s+{_TYPE_ITEM}\b")


def types_in(text: str) -> set:
    return set(types_ordered(text))


def types_ordered(text: str) -> list:
    """Event types named in text, in the order they are said."""
    hits = []
    for pat, typ in TYPE_PATTERNS:
        m = re.search(rf"\b(?:{pat})\b", text)
        if m:
            hits.append((m.start(), typ))
            text = re.sub(rf"\b(?:{pat})\b", lambda x: " " * len(x.group(0)), text)
    return [t for _, t in sorted(hits)]


DECISION_WORDS = {
    "approve": "APPROVE", "approves": "APPROVE", "approved": "APPROVE", "approving": "APPROVE",
    "hold": "HOLD", "holds": "HOLD", "held": "HOLD", "holding": "HOLD",
    "decline": "DECLINE", "declines": "DECLINE", "declined": "DECLINE", "declining": "DECLINE",
}
REASONS = {
    "account takeover": "ACCOUNT_TAKEOVER",
    "mule activity": "MULE_ACTIVITY",
    "social engineering scam": "SOCIAL_ENGINEERING_SCAM",
    "card testing": "CARD_TESTING",
    "dormant reactivation": "DORMANT_REACTIVATION",
}

SEGMENT_WORDS = [
    (r"expat(?:[ _-]famil(?:y|ies))?", "EXPAT_FAMILY"), (r"elderly", "ELDERLY"),
    (r"students?", "STUDENT"), (r"salaried", "SALARIED"), (r"business(?:es)?", "BUSINESS"),
    (r"general", "GENERAL"),
]
RAIL_WORDS = [(r"rtgs", "RTGS"), (r"npsb", "NPSB"), (r"beftn", "BEFTN"), (r"internal", "INTERNAL")]
ENTRY_WORDS = [(r"online", "ONLINE"), (r"point[- ]of[- ]sale|\bpos\b|in[- ]person|in[- ]store|at a terminal", "POS")]
VERDICT_WORDS = [(r"fraud", "FRAUD"), (r"legit(?:imate)?", "LEGIT")]

NUM = r"-?\d+"
TOK = "\u00a7"   # § delimits masked tokens


def _tok(kind: str, *parts: Any) -> str:
    return f" {TOK}{kind}:{':'.join(str(p) for p in parts)}{TOK} "


TOKEN_RE = re.compile(rf"{TOK}([a-z]+):([^{TOK}]*){TOK}")

# ----------------------------------------------------------------------------- masking


def _normalise(text: str) -> str:
    t = (text.replace("\u201c", '"').replace("\u201d", '"').replace("\u201e", '"')
         .replace("\u2018", "'").replace("\u2019", "'").replace("\u2013", "-").replace("\u2014", " - "))
    return re.sub(r"\s+", " ", t).strip()


def _mask_quotes(text: str, st: _State) -> str:
    out = []
    pos = 0
    for m in re.finditer(r'"([^"]*)"', text):
        out.append(text[pos:m.start()].lower())
        st.quotes.append(m.group(1))
        out.append(_tok("q", len(st.quotes) - 1))
        pos = m.end()
    out.append(text[pos:].lower())
    return "".join(out)


_ENUM_WORDS = sorted({v.lower() for vals in ENUMS.values() for v in vals if v[0].isalpha()}
                     | {"elderly", "students?", "salaried", "business", "expat family", "general",
                        "online", "point of sale", "legitimate"}, key=len, reverse=True)
VALUE_RE = (rf"(?:the string\s+{TOK}q:\d+{TOK}|{TOK}q:\d+{TOK}|{TOK}a:[0-9+\-]+{TOK}|\d+-\d+|\d+\+|the number\s+{NUM}|{NUM}"
            rf"|true|false|null|(?:{'|'.join(_ENUM_WORDS)})\b)")


def _parse_value_word(v: str, st: _State) -> Any:
    v = v.strip()
    m = re.fullmatch(rf"(?:the string\s+)?{TOK}q:(\d+){TOK}", v)
    if m:
        return st.quotes[int(m.group(1))]
    m = re.fullmatch(rf"{TOK}a:([0-9+\-]+){TOK}|(\d+-\d+|\d+\+)", v)
    if m:
        band = m.group(1) or m.group(2)
        if band not in ENUMS["age_band"]:
            raise ParseError(f"unknown age band {band!r}")
        return band
    m = re.fullmatch(rf"(?:the number\s+)?({NUM})", v)
    if m:
        return int(m.group(1))
    if v in ("true", "false"):
        return v == "true"
    if v == "null":
        return None
    # published enum value said in plain words
    for table in (RAIL_WORDS, SEGMENT_WORDS, ENTRY_WORDS, VERDICT_WORDS):
        for pat, val in table:
            if re.fullmatch(pat, v):
                return val
    up = v.upper()
    for vals in ENUMS.values():
        if up in vals:
            return up
    raise ParseError(f"unrecognised value {v!r}")


def _mask_lists(text: str, st: _State) -> str:
    # empty lists / empty groups said as one phrase
    text = re.sub(r"(?:is\s+)?(?:contains?\s+)?any of an empty list of (?:values|words|strings)(?:, ignoring case)?,? which is never true",
                  lambda m: _tok("l", "contains_any" if "contain" in m.group(0) else "in", _store_list(st, "x", [])), text)
    text = re.sub(r"(?:is\s+)?one of an empty list of values,? which is never true",
                  lambda m: _tok("l", "in", _store_list(st, "in", [])), text)
    text = re.sub(r"(?:is\s+)?none of an empty list of values,? which is always true",
                  lambda m: _tok("l", "not_in", _store_list(st, "not_in", [])), text)
    text = re.sub(r"all of an empty list of conditions (?:are|is) (?:met|true),? which is always true", _tok("k", "true"), text)
    text = re.sub(r"any(?: one)? of an empty list of conditions (?:is|are) (?:met|true),? which is never true", _tok("k", "false"), text)

    # a list of event types: 'the event type is one of: a transfer, a card payment, or a bill payment'
    def rep_types(m: re.Match) -> str:
        op = "not_in" if re.match(r"not|none", m.group(1)) else "in"
        return _tok("l", op, _store_list(st, op, list(st.typesets[int(m.group(2))])))
    text = re.sub(rf"\b(?:is|was)\s+(not one of|none of|not any of|one of|any of|among)(?: these| the following)?\s*:?\s*{TOK}t:(\d+){TOK}",
                  rep_types, text)

    sep = r"\s*(?:,\s*(?:and\s+|or\s+)?|\s+(?:and|or)\s+)\s*"
    lst = rf"(?P<items>{VALUE_RE}(?:{sep}{VALUE_RE})*)"
    pats = [
        (rf"\b(?:contains?|includes?|has)\s+any of (?:these|the following|the words|the strings)?(?:,?\s*ignoring case)?\s*:?\s*{lst}(?:,?\s*ignoring case)?", "contains_any"),
        (rf"\b(?:is|was)\s+(?:not one of|none of|not any of)(?: these| the following)?\s*:?\s*{lst}", "not_in"),
        (rf"\b(?:is|was)\s+(?:one of|any of|among)(?: these| the following)?\s*:?\s*{lst}", "in"),
    ]
    for pat, op in pats:
        def rep(m: re.Match, op=op) -> str:
            raw = re.split(sep, m.group("items"))
            vals = [_parse_value_word(x, st) for x in raw if x.strip()]
            return _tok("l", op, _store_list(st, op, vals))
        text = re.sub(pat, rep, text)
    return text


def _store_list(st: _State, op: str, vals: list) -> int:
    st.lists.append((op, vals))
    return len(st.lists) - 1


def _mask_age(text: str) -> str:
    text = re.sub(r"\b(?:aged?|age band(?: is)?|in the age band)\s+(?:of\s+)?(\d+)\s*(?:\+|or (?:more|older|over|above)|and (?:over|above|older))",
                  lambda m: _tok("a", f"{m.group(1)}+"), text)
    text = re.sub(r"\b(?:aged?|age band(?: is)?|in the age band)\s+(?:of\s+|between\s+|from\s+)?(\d+)\s*(?:-|to|and|through)\s*(\d+)",
                  lambda m: _tok("a", f"{m.group(1)}-{m.group(2)}"), text)
    return text


def _mask_feature_filters(text: str) -> str:
    """'transfers or MFS cash-outs of 10000 Taka or more' - a filter on counted events."""
    amt =r"(?:\s+taka|\s+tk)?"
    # '... of the same device whose amount is at least 10000': the key phrase may sit between
    mid = r"(?:(?:of|on|from|by|to|at|through|with)\s+(?:the\s+)?(?:same\s+|this\s+|that\s+)?(?:device|card|account|payee(?: account)?|customer|agent)\s+)?"
    lead = rf"(?P<lead>(?:payments?|transfers?|cash[- ]?outs?|cashouts?|transactions?|purchases?|charges?|§)\s*{mid})"
    pats = [
        (rf"{lead}(?:of|for|worth|each (?:of|worth))\s+(?:at least|no less than)\s+(\d+){amt}", "gte"),
        (rf"{lead}(?:of|for|worth|each (?:of|worth))\s+(\d+){amt}\s+or\s+more", "gte"),
        (rf"{lead}(?:of|for|worth|each (?:of|worth))\s+(?:no more than|at most)\s+(\d+){amt}", "lte"),
        (rf"{lead}(?:of|for|worth|each (?:of|worth))\s+(\d+){amt}\s+or\s+less", "lte"),
        (rf"{lead}(?:whose|where the|with an?|with) amount (?:is|was|of)\s+(?:at least|no less than)\s+(\d+){amt}", "gte"),
        (rf"{lead}(?:whose|where the|with an?|with) amount (?:is|was|of)\s+(\d+){amt}\s+or\s+more", "gte"),
        (rf"{lead}(?:whose|where the|with an?|with) amount (?:is|was|of)\s+(?:no more than|at most)\s+(\d+){amt}", "lte"),
        (rf"{lead}(?:whose|where the|with an?|with) amount (?:is|was|of)\s+(\d+){amt}\s+or\s+less", "lte"),
    ]
    for pat, op in pats:
        text = re.sub(pat, lambda m, op=op: m.group("lead") + _tok("f", op, m.group(2)), text)
    return text


UNIT = r"(?:\s+(?:taka|tk|minutes?|mins?|times?|days?|percent|per cent|%|hours?|ago|outgoing|payments?|transfers?|cash[- ]?outs?|logins?|failed|different|distinct|agents?|devices?|accounts?|customers?|people|senders?|payers?|card|bill))"


def _mask_comparators(text: str) -> str:
    pats = [
        (rf"\bno (?:more|greater|higher) than\s+(?:the number\s+)?({NUM})", "lte"),
        (rf"\bno (?:less|fewer|lower) than\s+(?:the number\s+)?({NUM})", "gte"),
        (rf"\bat least\s+(?:the number\s+)?({NUM})", "gte"),
        (rf"\bat most\s+(?:the number\s+)?({NUM})", "lte"),
        (rf"\b(?:more|greater|higher|larger|bigger) than\s+(?:the number\s+)?({NUM})", "gt"),
        (rf"\b(?:less|fewer|lower|smaller) than\s+(?:the number\s+)?({NUM})", "lt"),
    ]
    for pat, op in pats:
        text = re.sub(pat, lambda m, op=op: _tok("c", op, m.group(1)), text)

    def rep_or(m: re.Match) -> str:
        op = "gte" if m.group(3) in ("more", "greater", "higher", "above", "over", "longer") else "lte"
        return _tok("c", op, m.group(1)) + (m.group(2) or "")
    text = re.sub(rf"(?<![\w\u00a7:])({NUM})((?:{UNIT}){{0,3}})\s+or\s+(more|greater|higher|above|over|longer|less|fewer|lower|under|below|shorter|sooner)\b",
                  rep_or, text)

    # equality / inequality / missing
    text = re.sub(r"\b(?:is|are|was)\s+(?:missing or null|null or missing|missing|absent or null|not present)\b", _tok("m", "x"), text)
    val = rf"(?P<v>the string\s+{TOK}q:\d+{TOK}|{TOK}q:\d+{TOK}|the number\s+{NUM}|{NUM}|true|false|null)"
    text = re.sub(rf"\b(?:is|was)\s+(?:not equal to|something other than|other than|different from|not)\s+{val}",
                  lambda m: _tok("e", "neq", _enc(m.group("v"))), text)
    text = re.sub(rf"\b(?:is|was)\s+(?:equal to|exactly|the same as)\s+{val}|\b(?:equals|equal to)\s+{val.replace('?P<v>', '?P<w>')}",
                  lambda m: _tok("e", "eq", _enc(m.group("v") or m.group("w"))), text)
    text = re.sub(rf"\b(?:is|was|are|were)\s+(?P<v>{TOK}q:\d+{TOK}|true|false|null|the number\s+{NUM}|the string\s+{TOK}q:\d+{TOK})",
                  lambda m: _tok("e", "eq", _enc(m.group("v"))), text)
    text = re.sub(rf"\b(?:is|was|are|were)\s+(?:exactly\s+)?(?P<v>{NUM})(?![\d+\-])(?!\s*(?:percent|per cent|%))",
                  lambda m: _tok("e", "eq", _enc(m.group("v"))), text)
    return text


def _enc(v: str) -> str:
    v = v.strip()
    m = re.fullmatch(rf"(?:the string\s+)?{TOK}q:(\d+){TOK}", v)
    if m:
        return f"q{m.group(1)}"
    m = re.fullmatch(rf"(?:the number\s+)?({NUM})", v)
    if m:
        return f"n{m.group(1)}"
    return v  # true / false / null


def _dec(v: str, st: _State) -> Any:
    if v.startswith("q"):
        return st.quotes[int(v[1:])]
    if v.startswith("n"):
        return int(v[1:])
    return {"true": True, "false": False, "null": None}[v]


def _mask_structure(text: str, st: _State) -> str:
    # parentheticals (type lists, clarifications)
    def par(m: re.Match) -> str:
        f = _paren_filter(m.group(1))
        if f:
            return _tok("f", *f)
        st.parens.append(m.group(1))
        return _tok("p", len(st.parens) - 1)
    text = re.sub(r"\(([^()]*)\)", par, text)

    def tl(m: re.Match) -> str:
        st.typesets.append(tuple(types_ordered(m.group(0))))
        return _tok("t", len(st.typesets) - 1)
    text = ONEOF_TYPES_RE.sub(lambda m: m.group("pre") + tl(re.match(r"[\s\S]*", m.group("items"))), text)
    text = TYPE_LIST_RE.sub(tl, text)
    return text


_PAREN_FILTER = re.compile(
    r"(?:(?:with an?|whose|where the|each)\s+)?(?:amount|worth|value)?\s*(?:is\s+|was\s+|of\s+)?"
    r"(?P<a>at least|no less than|at most|no more than)?\s*(?P<n>\d+)\s*(?:taka|tk)?\s*(?:or\s+(?P<b>more|above|over|less|below|under))?")


def _paren_filter(content: str) -> Optional[tuple]:
    """'(amount 100 or less)' qualifies the counted events: an amount filter, not a remark."""
    c = content.strip().lower()
    m = _PAREN_FILTER.fullmatch(c)
    if not m or bool(m.group("a")) == bool(m.group("b")):
        return None
    if not re.search(r"amount|worth|value|taka|tk", c):
        return None
    up = (m.group("a") in ("at least", "no less than")) or (m.group("b") in ("more", "above", "over"))
    return ("gte" if up else "lte", m.group("n"))


FILLERS = [
    r"on top of (?:both of |all of |each of )?(?:those|that|these|this|them|it)(?: two| three)?,?",
    r"in addition(?: to (?:that|those|this))?,?", r"additionally,?", r"on top of all that,?",
    r"together with that,?", r"besides that,?", r"what's more,?", r"furthermore,?", r"moreover,?",
    r"\balso\b", r"\bstill\b(?! (?:spend|use|withdraw|send|pay))", r"\bat the same time\b", r"\bboth hold\b", r"\bboth are true\b",
]
CONNECTIVES = [
    (r"\bit(?:'s| is| isn't| is not)? not the case that\b|\bit isn't the case that\b|\bit is false that\b", " \u00a7k:not\u00a7 "),
    (r"\b(?:all|each) of (?:these|the following)(?: conditions| things)?(?: (?:are|is|hold|holds) (?:true|met)| hold| apply| are met)?\s*:?", " \u00a7k:all\u00a7 "),
    (r"\b(?:any one|any|at least one|one or more) of (?:these|the following)(?: conditions| things)?(?: (?:is|are|holds?) (?:true|met)| holds?| applies)?\s*:?", " \u00a7k:any\u00a7 "),
    (r"\b(two|three|four|five|six|2|3|4|5|6) things(?: (?:come|coming|are|all|must|hold|happen)(?: (?:together|true|hold|be true|at once|all true|both true|both hold|all hold))*)?\s*:?", None),
    (r"\bboth\b", " \u00a7k:both\u00a7 "),
    (r"\beither\b", " \u00a7k:either\u00a7 "),
    (r"\bas well as\b", " and "),
]
NUM_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


_CUR = r"(?:this|the current) (?:one|event|payment|transfer|transaction|card payment|cash[- ]?out|mfs cash[- ]?out|bill payment)(?: itself)?"
INCL_CLAUSE = (rf"(?:{_CUR} (?:also |too |as well )?(?:counts?|counting|included|counted|is included|is counted)(?: too| as well)?(?: if it qualifies)?"
               rf"|(?:including|counting|with|plus) {_CUR}(?: too| as well)?"
               rf"|not counting {_CUR}|excluding {_CUR}|without {_CUR}"
               rf"|{_CUR} (?:excluded|not included|not counted|is not counted|is not included|does not count|doesn't count))")


def _mask_inclusion(text: str) -> str:
    """', this one included,' must not split the leaf it qualifies."""
    def rep(m: re.Match) -> str:
        neg = re.search(r"not|exclud|without|doesn't|does not", m.group(1))
        return _tok("i", "exc" if neg else "inc")
    return re.sub(rf"\s*,?\s*({INCL_CLAUSE})\s*,?\s*(?=\S)", lambda m: rep(m) + " ", text)


def _mask_connectives(text: str) -> str:
    text = _mask_inclusion(text)
    for f in FILLERS:
        text = re.sub(rf"\b{f}", " ", text)
    for pat, rep in CONNECTIVES:
        if rep is None:
            text = re.sub(pat, lambda m: _tok("k", "nall", NUM_WORDS.get(m.group(1), m.group(1))), text)
        else:
            text = re.sub(pat, rep, text)
    return text


# ----------------------------------------------------------------------------- outcome

def _extract_outcome(text: str) -> tuple[dict, bool, str]:
    """Returns (then, stop, text_with_outcome_removed)."""
    spans: list[tuple[int, int]] = []

    # stop / continue
    stop_re = re.compile(
        r"(?:(?:,\s*)?(?:and\s+|then\s+)*(?:(?:once|if|when|after) (?:that|this|it|the rule|this rule) (?:matches|has matched|fires),?\s*)?)"
        r"(?:(?:don't|do not|doesn't|does not|never|no need to|you don't need to|there's no need to)\s+(?:check|evaluate|look at|consider|go on to)\s+(?:any\s+)?(?:further|more|other|later|remaining|subsequent)\s+rules?|without checking any (?:further|more|other) rules?)")
    cont_re = re.compile(
        r"(?:(?:,\s*)?(?:and\s+|then\s+)*)(?:keep checking the rest(?: of the rules)?|keep checking(?: the other| the remaining| later)? rules|carry on checking(?: the rest)?|continue checking(?: the rest| the other rules| the remaining rules)?|keep going with the rest)")
    stops = list(stop_re.finditer(text))
    conts = list(cont_re.finditer(text))
    if len(stops) + len(conts) != 1:
        raise ParseError("stop flag not said exactly once")
    stop = bool(stops)
    m = (stops or conts)[0]
    spans.append(m.span())

    # freeze
    fr = list(re.finditer(r"(?:(?:,\s*)?(?:and\s+)?(?:also\s+)?)(?:freezes?|freezing)\s+(?:the|this|their|the customer's)\s+account|(?:,\s*)?(?:and\s+)?(?:the|this) account (?:gets|is|should be) frozen", text))
    if len(fr) > 1:
        raise ParseError("freeze said more than once")
    freeze = bool(fr)
    if fr:
        spans.append(fr[0].span())

    # reason
    rs = list(re.finditer(r"(?:(?:,\s*)?(?:as|for|flagged as|under)\s+(?:an?\s+)?)(account takeover|mule activity|social engineering scam|card testing|dormant reactivation)\b(?:\s+case)?|(?:,\s*)?with no fraud reason", text))
    if len(rs) != 1:
        raise ParseError("reason not said exactly once")
    reason = REASONS[rs[0].group(1)] if rs[0].group(1) else "NONE"
    spans.append(rs[0].span())

    # decision
    dec_re = re.compile(
        r"(?:(?:then\s+|you should\s+|we should\s+|should\s+|please\s+|just\s+)*)"
        r"\b(approve|hold|decline)s?\b(?:\s+(?:it|this|the (?:payment|transaction|transfer|event|request|one)))?"
        r"(?:\s+for (?:the )?analysts?(?: to review| to look at)?)?"
        r"|\b(?:it\s+|the payment\s+|the transaction\s+)?(?:should|must|will|is to|gets|has to)\s+(?:be\s+)?(approved|held|declined)\b(?:\s+for (?:the )?analysts?)?")
    ds = list(dec_re.finditer(text))
    words = {DECISION_WORDS[(d.group(1) or d.group(2))] for d in ds}
    if len(words) != 1:
        # any stray decision words elsewhere are a sign we misunderstood
        raise ParseError("decision not said exactly once")
    if len(ds) != 1:
        raise ParseError("decision phrase repeated")
    spans.append(ds[0].span())
    decision = words.pop()
    stray = re.findall(r"\b(?:approv\w*|hold\w*|held|declin\w*)\b", _cut(text, spans))
    if stray:
        raise ParseError(f"stray decision word {stray}")
    then = {"decision": decision, "reason": reason, "freeze": bool(freeze and decision == "DECLINE")}
    if freeze and decision != "DECLINE":
        raise ParseError("freeze on a non-DECLINE rule")
    return then, stop, _cut(text, spans)


def _cut(text: str, spans: list[tuple[int, int]]) -> str:
    out, pos = [], 0
    for a, b in sorted(spans):
        if a < pos:
            a = pos
        out.append(text[pos:a])
        out.append(" \u27c2 ")
        pos = max(pos, b)
    out.append(text[pos:])
    return "".join(out)


LEAD_FILLER = re.compile(r"^(?:[\s,.;:]|\band\b|\bthen\b|\bso\b|\bif\b|\bwhen\b|\bwhenever\b|\bprovided(?: that)?\b|\bin case\b|\bbut\b|\bonly\b|\bin that case\b|\bit\b(?= (?:if|when))|\bthe moment\b|\bany time\b|\bwe\b(?= (?:see|find))|\bwe see that\b|\bwe find that\b|\bwhere\b)+")
TRAIL_FILLER = re.compile(r"(?:[\s,.;:]|\band\b|\bthen\b|\bonce (?:that|this|it) matches\b|\bif (?:that|this|it) matches\b|\bin that case\b|\bif so\b|\byou should\b|\bwe should\b|\bplease\b|\bshould\b)+$")


def _condition_text(rest: str) -> str:
    segs = []
    for seg in rest.split("\u27c2"):
        s = seg
        while True:
            n = LEAD_FILLER.sub("", s)
            n = TRAIL_FILLER.sub("", n)
            if n == s:
                break
            s = n
        if s.strip():
            segs.append(s.strip())
    if len(segs) != 1:
        raise ParseError(f"condition is not one contiguous clause: {segs}")
    return segs[0]


# ----------------------------------------------------------------------------- skeleton

TOKEN_SPLIT = re.compile(rf"({TOK}[a-z]+:[^{TOK}]*{TOK}|[,;:]|\.(?!\d))")


def _tokens(text: str) -> list[str]:
    toks: list[str] = []
    for part in TOKEN_SPLIT.split(text):
        if not part or not part.strip():
            continue
        if part.startswith(TOK) or part in (",", ";", ":", "."):
            toks.append(part)
        else:
            toks.extend(part.split())
    return toks


class _P:
    def __init__(self, toks: list[str], st: _State):
        self.t = toks
        self.i = 0
        self.st = st

    def peek(self, k: int = 0) -> Optional[str]:
        j = self.i + k
        return self.t[j] if j < len(self.t) else None

    def eat(self) -> str:
        tok = self.t[self.i]
        self.i += 1
        return tok

    def at_end(self) -> bool:
        return self.i >= len(self.t)

    # separator: [,;] [and|or] | and | or
    def sep(self) -> Optional[str]:
        j = self.i
        punct = False
        while j < len(self.t) and self.t[j] in (",", ";", ".", ":"):
            punct = True
            j += 1
        conj = None
        if j < len(self.t) and self.t[j] in ("and", "or"):
            conj = self.t[j]
            j += 1
            if j < len(self.t) and self.t[j] in ("then",):
                j += 1
        if not punct and conj is None:
            return None
        if j >= len(self.t):
            return None
        self.i = j
        return conj or ","

    def item(self) -> dict:
        tok = self.peek()
        if tok is None:
            raise ParseError("expected a condition")
        if tok == f"{TOK}k:not{TOK}":
            self.eat()
            return {"not": self.item()}
        if tok == f"{TOK}k:true{TOK}":
            self.eat()
            return {"all": []}
        if tok == f"{TOK}k:false{TOK}":
            self.eat()
            return {"any": []}
        if tok == f"{TOK}k:both{TOK}":
            self.eat()
            a = self.item()
            s = self.sep()
            if s != "and":
                raise ParseError("'both' without 'and'")
            b = self.item()
            return {"all": [a, b]}
        if tok == f"{TOK}k:either{TOK}":
            self.eat()
            items = [self.item()]
            while True:
                save = self.i
                s = self.sep()
                if s == "or":
                    items.append(self.item())
                    continue
                if s == "," and self._looks_like_list_continuation():
                    items.append(self.item())
                    continue
                self.i = save
                break
            if len(items) < 2:
                raise ParseError("'either' without 'or'")
            return {"any": items}
        if tok in (f"{TOK}k:all{TOK}", f"{TOK}k:any{TOK}") or tok.startswith(f"{TOK}k:nall:"):
            self.eat()
            kind = "any" if tok == f"{TOK}k:any{TOK}" else "all"
            while self.peek() in (":", ","):
                self.eat()
            items, conj = self.list_items()
            if conj == "or" and kind == "all" and not tok.startswith(f"{TOK}k:nall"):
                raise ParseError("'all of these' joined with 'or'")
            if tok.startswith(f"{TOK}k:nall:"):
                n = int(tok[len(TOK) + 7:-1])
                if n != len(items):
                    raise ParseError(f"said {n} things, found {len(items)}")
                if conj == "or":
                    raise ParseError("'N things' joined with 'or'")
            return {kind: items}
        return self.leaf()

    def _looks_like_list_continuation(self) -> bool:
        # 'either A, B or C' : a comma followed by more items ending with 'or'
        rest = self.t[self.i:]
        return "or" in rest

    def list_items(self) -> tuple[list[dict], Optional[str]]:
        items = [self.item()]
        conj = None
        while True:
            save = self.i
            s = self.sep()
            if s is None:
                self.i = save
                break
            if s in ("and", "or"):
                if conj and conj != s:
                    raise ParseError("mixed and/or in one list")
                conj = s
            items.append(self.item())
        return items, conj

    def leaf(self) -> dict:
        words = []
        while not self.at_end():
            tok = self.peek()
            if tok in (",", ";", ".", ":", "and", "or"):
                break
            if tok.startswith(f"{TOK}k:"):
                break
            words.append(self.eat())
        if not words:
            raise ParseError(f"empty condition near {self.peek()!r}")
        try:
            return resolve_leaf(" ".join(words), self.st)
        except ParseError as e:
            if not self.st.lenient:
                raise
            self.st.mark_loose(f"unknown leaf read as missing: {e}")
            return {"fact": "undefined.unparsed", "op": "eq", "value": None}


def parse_condition(cond_text: str, st: _State) -> dict:
    p = _P(_tokens(cond_text), st)
    items, conj = p.list_items()
    while not p.at_end() and p.peek() in (",", ";", ".", ":"):
        p.eat()
    if not p.at_end():
        raise ParseError(f"unparsed tail: {' '.join(p.t[p.i:])!r}")
    if len(items) == 1:
        return items[0]
    if conj is None:
        raise ParseError("list without 'and'/'or'")
    return {"all" if conj == "and" else "any": items}


# ----------------------------------------------------------------------------- leaves

WINDOW_RE = re.compile(
    r"\b(?:in|during|over|across|within|for)?\s*the\s+(?:last\s+|past\s+|previous\s+|preceding\s+)?(\d+)\s+minutes?\s+(?:before|leading up to|prior to|preceding|up to|ahead of)\b"
    r"|\b(?:in|during|over)\s+the\s+(?:last|past|previous|preceding)\s+(\d+)\s+minutes?\b")
INCLUDE_RE = re.compile(r"including (?:this|the current) (?:one|event|payment|transfer|cash[- ]?out|transaction)|(?:this|the current) (?:one|event|payment|transfer|transaction|cash[- ]?out) included|counting (?:this|the current) (?:one|event|payment|transfer)|(?:this|the current) (?:one|event|payment|transfer|cash[- ]?out) (?:also |itself )?counts|as well as this one|with this one|plus this one|this one too")
EXCLUDE_RE = re.compile(r"not counting (?:this|the current)|excluding (?:this|the current)|(?:this|the current) (?:one|event|payment) (?:does not|doesn't) count|other than this one|apart from this one|besides this one")


def _comparator(leaf: str, st: _State) -> tuple[Optional[tuple], str]:
    """Find exactly one comparator token; return ((op, value), leaf_without_it)."""
    found = []
    for m in TOKEN_RE.finditer(leaf):
        kind, body = m.group(1), m.group(2)
        if kind == "c":
            op, v = body.split(":")
            found.append(((op, int(v)), m.span()))
        elif kind == "e":
            op, v = body.split(":", 1)
            found.append(((op, _dec(v, st)), m.span()))
        elif kind == "l":
            op, idx = body.split(":")
            found.append(((st.lists[int(idx)][0], list(st.lists[int(idx)][1])), m.span()))
        elif kind == "m":
            found.append((("is_missing", None), m.span()))
    if len(found) > 1:
        raise ParseError(f"several comparisons in one condition: {leaf!r}")
    if not found:
        return None, leaf
    (cmp, (a, b)) = found[0]
    return cmp, leaf[:a] + " \u2218 " + leaf[b:]


def _quotes_in(text: str, st: _State) -> list[str]:
    return [st.quotes[int(i)] for i in re.findall(rf"{TOK}q:(\d+){TOK}", text)]


def _expand(text: str, st: _State) -> str:
    """Replace parenthetical / type-list tokens by their text for keyword spotting."""
    def r(m: re.Match) -> str:
        k, b = m.group(1), m.group(2)
        if k == "p":
            return " " + st.parens[int(b)] + " "
        if k == "t":
            return " " + " or ".join(_TYPE_NAME[t] for t in st.typesets[int(b)]) + " "
        return m.group(0)
    return TOKEN_RE.sub(r, text)


_TYPE_NAME = {"TRANSFER": "transfers", "MFS_CASHOUT": "mfs cash-outs", "CARD_TXN": "card payments",
              "BILL_PAY": "bill payments", "LOGIN": "logins"}


def resolve_leaf(leaf: str, st: _State) -> dict:
    leaf = re.sub(r"\s+", " ", leaf).strip()
    cmp, subj = _comparator(leaf, st)
    exp = _expand(subj, st)

    res = _feature_leaf(exp, cmp, st)
    if res is not None:
        return res
    return _field_leaf(exp, cmp, st)


def _leaf(fact: str, cmp: tuple) -> dict:
    op, v = cmp
    return {"fact": fact, "op": op, "value": v}


# ------------------------------------------------------------------ features

def _feature_leaf(exp: str, cmp: Optional[tuple], st: _State) -> Optional[dict]:
    w = WINDOW_RE.search(exp)
    window = int(w.group(1) or w.group(2)) if w else None
    s = exp

    out4 = bool(re.search(r"outgoing payments?|payments? out|outgoing transactions?", s))
    types = types_in(s)
    if out4:
        if types and types < set(MONEY_OUT):
            # 'outgoing payment (transfer or MFS cash-out)': the list narrows the outgoing set
            pass
        else:
            if types and not types <= set(MONEY_OUT):
                st.mark_loose("outgoing payments with odd type list")
            types = set(MONEY_OUT)

    # what is measured
    kind = None
    field = None
    filt = None
    since_cue = re.search(r"minutes? (?:ago|since|before now|have passed|has passed|had passed|elapsed)|minutes? (?:after|from)|since (?:the|their|its|this|that)|how long since|ago", s)
    last_cue = re.search(r"\b(?:latest|last|most recent|previous|prior|earlier)\b", s)

    if re.search(r"\bmemo\b|\bnote\b", s) and last_cue and not window:
        kind, field = "last", "memo"
    elif re.search(r"\b(?:reset )?method\b|how .* (?:password )?(?:was )?reset", s) and last_cue and "reset" in s:
        kind, field = "last", "method"
        types = {"PASSWORD_RESET"}
    elif re.search(r"new device|device (?:they|the customer|it) (?:moved|switched|changed) to|device .* (?:moved|switched|changed) to", s) and last_cue:
        kind, field = "last", "new_device_id"
        types = {"DEVICE_CHANGE"}
    elif window is not None:
        if re.search(r"\b(?:total|sum|summed|add(?:ed|s)? up|combined|altogether|in total|amounts? added)\b", s):
            kind, field = "sum", "amount"
        elif re.search(r"\b(?:largest|biggest|highest|maximum|max|single largest|top)\b", s):
            kind, field = "max", "amount"
        elif re.search(r"\b(?:different|distinct|separate|unique)\b", s):
            kind = "distinct"
            if re.search(r"\bagents?\b", s):
                field = "agent_id"
            elif re.search(r"\bdevices?\b(?! change)", s) and not re.search(r"(?:same|this|that|the) device\b", s.replace("devices", "")):
                field = "device_id"
            elif re.search(r"\b(?:customers?|people|persons?|users?)\b", s) and re.search(r"(?:same|this|that|the) device", s):
                field = "customer.id"
            elif re.search(r"\b(?:accounts?|senders?|payers?|sources?)\b", s):
                field = "account_id"
            elif re.search(r"\bdevices?\b", s):
                field = "device_id"
            else:
                raise ParseError(f"distinct what? {s!r}")
        else:
            kind = "count"
    elif since_cue:
        kind = "since"
    else:
        return None

    # event types of the measured events
    if re.search(r"fail(?:ed|s|ing|ure)?\b|unsuccessful|wrong password|couldn't log|could not log|did not succeed", s) and \
            re.search(r"log(?:-| )?in|logins?|sign(?:-| )?in", s):
        types = {"LOGIN"}
        filt = "login_failed"
    elif re.search(r"successful(?:ly)?|succeeded|worked", s) and re.search(r"log(?:-| )?(?:ged )?in|logins?|sign", s):
        types = {"LOGIN"}
        filt = "login_ok"
    elif re.search(r"\bsim\b", s):
        types = {"SIM_SWAP"}
    elif re.search(r"device change|changed (?:their |the |his |her )?device|moved (?:the account )?to a new device|switched devices?|device (?:was )?(?:changed|switched)", s) and kind == "since":
        types = {"DEVICE_CHANGE"}
    elif re.search(r"password", s) and kind in ("since", "last"):
        types = {"PASSWORD_RESET"}
    elif re.search(r"log(?:ged)? in|logins?", s) and not types:
        types = {"LOGIN"}
    if kind == "distinct" and field in ("agent_id",) and not types:
        types = {"MFS_CASHOUT"}
    if kind == "distinct" and field == "device_id" and not types:
        types = {"LOGIN"}
    if kind == "distinct" and field == "account_id" and not types:
        types = {"TRANSFER"}
    if kind == "last" and field == "memo" and not types:
        raise ParseError("memo of the latest what?")
    if kind == "since" and not types:
        return None  # 'days ago' / 'minutes ago' on a built-in or customer field

    # filters on counted events
    fm = re.search(rf"{TOK}f:(gte|lte):(\d+){TOK}", s)
    if fm:
        filt = {("gte", "10000"): "amount_gte_10000", ("lte", "100"): "amount_lte_100"}.get(fm.groups(), "undefined")
    elif kind in ("count", "sum") and re.search(r"\b(?:small|smaller|tiny|large|big|high[- ]value|low[- ]value)\b", s):
        st.mark_loose("size adjective without an amount filter")
    if kind == "sum" and re.search(r"new payees?|payees? (?:they|the customer|this customer|it) (?:had |has )?never paid|never(?:-| )paid|first[- ]time payees?|payees? .* never .* before", s):
        filt = "payee_new"

    if not types:
        raise ParseError(f"feature without event types: {s!r}")

    # key
    keys = set()
    if re.search(r"(?:same|this|that|the|their|its)\s+(?:payee|receiving account|recipient|beneficiary)|to (?:it|them)\b|same counterparty", s):
        keys.add("counterparty.account_id")
    if re.search(r"(?:same|this|that|the|their|its)\s+card\b", s):
        keys.add("card_id")
    if re.search(r"(?:same|this|that|the|their|its)\s+device\b(?! change)", s):
        keys.add("device_id")
    if re.search(r"(?:same|this|that|the)\s+customer\b|\bthe customer(?:'s)?\b|\bthey\b|\btheir\b", s):
        keys.add("customer.id")
    if re.search(r"(?:same|this|that|the|their|its)\s+account\b(?!'s? (?:age|opened))", s):
        keys.add("account_id")

    if f"{TOK}i:inc{TOK}" in s or INCLUDE_RE.search(s):
        inc = True
    elif f"{TOK}i:exc{TOK}" in s or EXCLUDE_RE.search(s):
        inc = False
    else:
        inc = None

    cands = []
    for f in FEATURES.values():
        if f.kind != kind or set(f.types) != types:
            continue
        if kind in ("count", "sum", "max", "distinct") and f.window != window:
            continue
        if (f.filter or None) != (filt or None):
            continue
        if kind in ("distinct", "last") and f.field != field:
            continue
        cands.append(f)

    if not cands:
        # same family but an undefined window -> deliberately undefined (missing)
        family = [f for f in FEATURES.values() if f.kind == kind and set(f.types) == types
                  and (f.filter or None) == (filt or None) and (kind not in ("distinct", "last") or f.field == field)]
        if family and window is not None:
            fact = f"undefined.{kind}_{'_'.join(sorted(types)).lower()}_{window}m"
            return _finish_undefined(fact, cmp, st)
        if filt == "undefined":
            return _finish_undefined("undefined.filtered_count", cmp, st)
        raise ParseError(f"no feature fits {s!r} kind={kind} types={types} window={window} filter={filt}")

    if len(cands) > 1 and inc is not None:
        narrowed = [f for f in cands if f.include_current == inc]
        cands = narrowed or cands
    if len(cands) > 1:
        narrowed = [f for f in cands if f.key in keys]
        if narrowed:
            cands = narrowed
    if len(cands) > 1:
        narrowed = [f for f in cands if not f.include_current]
        if len(narrowed) == 1:
            cands = narrowed
            # 'the earlier transfers ... before this event' already leaves the current one out
            if not re.search(r"\b(?:earlier|previous|prior|before this)\b", s):
                st.mark_loose("inclusion of the current event not said")
    if len(cands) != 1:
        raise ParseError(f"ambiguous feature: {[c.name for c in cands]}")
    f = cands[0]
    if inc is not None and f.include_current != inc:
        st.mark_loose(f"{f.name}: inclusion said differently")
    if keys and f.key not in keys:
        st.mark_loose(f"{f.name}: key {f.key} not said ({keys})")

    if cmp is None:
        # 'the customer has failed to log in at least ...' always has a comparator;
        # memo/method/device are compared against quoted values
        q = _quotes_in(exp_strip_tokens(s), st)
        raise ParseError(f"feature {f.name} without a comparison")
    return _leaf(f.name, cmp)


def exp_strip_tokens(s: str) -> str:
    return s


def _finish_undefined(fact: str, cmp: Optional[tuple], st: _State) -> dict:
    if cmp is None:
        raise ParseError("undefined fact without a comparison")
    return _leaf(fact, cmp)


# ------------------------------------------------------------------ fields and built-ins

def _enum_in(s: str, table: list) -> list:
    hits = []
    for pat, val in table:
        if re.search(rf"\b(?:{pat})\b", s):
            hits.append(val)
    return hits


def _neg(s: str) -> bool:
    return bool(re.search(r"\b(?:not|isn't|wasn't|aren't|doesn't|didn't|hasn't|haven't|never|no)\b", s))


def _field_leaf(s: str, cmp: Optional[tuple], st: _State) -> dict:
    s0 = s
    # ---------------- built-ins
    if re.search(r"percent|percentage|per cent|%", s):
        avg = r"(?:the customer's |their )?(?:average|usual|typical|normal) monthly (?:outgoing )?(?:amount|spend(?:ing)?|outgoings?|outflow)"
        pre, _, post = s.partition("∘")
        if re.search(rf"amount (?:is |was )?(?:as )?(?:a )?(?:percent(?:age)?|per cent) of {avg}", pre) and cmp:
            # '... is 200 percent or more': the unit after the number is expected here
            return _need(cmp, "txn.amount_pct_of_monthly_avg",
                         re.sub(r"∘\s*(?:(?:percent|per cent)\b|%)", "∘", s0))
        if re.search(r"\bamount\b", pre) and re.fullmatch(rf"\s*(?:percent|per cent|%)\s+of\s+{avg}\s*", post) and cmp:
            return _leaf("txn.amount_pct_of_monthly_avg", cmp)
        raise ParseError(f"percentage of something the table may not define: {s!r}")
    if re.search(r"(?:average|usual|typical|normal) monthly|monthly average|average (?:outgoing )?(?:amount|spend(?:ing)?) (?:per|a|each) month", s):
        return _need(cmp, "event.customer.avg_monthly_out", s0)
    if re.search(r"\bbalance\b|could (?:still )?spend|can (?:still )?spend|available to spend|left to spend|available amount", s):
        return _need(cmp, "account.balance", s0)
    if re.search(r"\bhour\b|o'clock|on a (?:dhaka )?clock|clock in dhaka|dhaka clock", s):
        return _need(cmp, "txn.hour", s0)
    if re.search(r"first paid|first sent|first (?:made a )?payment to|first transferred", s):
        if re.search(r"days?", s):
            return _need(cmp, "counterparty.first_seen_days", s0)
        if cmp is not None and (cmp[0] == "is_missing" or isinstance(cmp[1], str)
                                or (isinstance(cmp[1], list) and all(isinstance(x, str) for x in cmp[1]))):
            return _leaf("event.counterparty.first_seen", cmp)
    if re.search(r"beneficiar|saved (?:this |the )?payee|added (?:this |the )?payee|added as a payee|saved as a payee", s):
        return _need(cmp, "counterparty.mins_since_beneficiary_add", s0)
    if re.search(r"confirmed|fraudster", s):
        if cmp is not None:
            return _leaf("counterparty.confirmed_fraud", cmp)
        val = not _neg(s)
        if not val:
            st.mark_loose("negated confirmed_fraud")
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": val}
    if re.search(r"never paid|paid before|new payee|payee (?:is|was) new|never sent money|first time (?:they|the customer) pay|has paid (?:them|this payee|the payee)", s):
        if cmp is not None:
            return _leaf("counterparty.is_new", cmp)
        if re.search(r"never paid|new payee|payee (?:is|was) new|never sent money|first time", s) and not re.search(r"\b(?:not|isn't|wasn't)\b", s):
            return {"fact": "counterparty.is_new", "op": "eq", "value": True}
        if re.search(r"(?:has|have|had) (?:already )?paid .* before|paid before|is not new|isn't new|already paid", s) and "never" not in s:
            return {"fact": "counterparty.is_new", "op": "eq", "value": False}
        raise ParseError(f"is_new phrasing: {s!r}")
    if re.search(r"home|usual (?:city|district|place|location)|where (?:they|the customer) (?:usually|normally) (?:is|are|lives?)", s):
        if cmp is not None and isinstance(cmp[1], str):
            if re.search(r"where (?:it|this|the (?:event|payment|transfer|cash[- ]?out)) (?:was|is) made|made in|made from|event'?s? (?:city|place)", s):
                st.mark_loose("geo compared with string while home mentioned")
            return _leaf("event.customer.home_geo", cmp)
        if cmp is not None:
            return _leaf("txn.geo_is_home", cmp)
        away = re.search(r"away from|outside|not (?:made )?(?:in|from)|other than|isn't|wasn't|is not|was not|differs?|different", s)
        return {"fact": "txn.geo_is_home", "op": "eq", "value": not away}

    # ---------------- enums said in words
    if re.search(r"\brail\b|sent (?:by|over|via|through|on|using)|\bby (?:rtgs|npsb|beftn)\b|\bover (?:rtgs|npsb|beftn)\b|internal transfer|(?:rtgs|npsb|beftn) transfer", s):
        if cmp is not None:
            return _leaf("event.rail", cmp)
        hits = _enum_in(s, RAIL_WORDS)
        if len(hits) == 1:
            return {"fact": "event.rail", "op": "neq" if _neg(s) else "eq", "value": hits[0]} if not _neg(s) else _loose_neg(st, "event.rail", hits[0])
        raise ParseError(f"rail phrasing: {s!r}")
    if re.search(r"\bsegment\b|elderly|\bstudents?\b|salaried|business customers?|expat|general customers?|customer is (?:a |an )?(?:student|business)", s):
        if cmp is not None:
            return _leaf("event.customer.segment", cmp)
        hits = _enum_in(s, SEGMENT_WORDS)
        if len(hits) == 1:
            return {"fact": "event.customer.segment", "op": "eq", "value": hits[0]} if not _neg(s) else _loose_neg(st, "event.customer.segment", hits[0])
        raise ParseError(f"segment phrasing: {s!r}")
    am = re.search(rf"{TOK}a:([0-9+\-]+){TOK}", s)
    if am or re.search(r"age band|age group|\baged?\b", s):
        if cmp is not None:
            return _leaf("event.customer.age_band", cmp)
        if am and am.group(1) in ENUMS["age_band"]:
            return {"fact": "event.customer.age_band", "op": "eq", "value": am.group(1)} if not _neg(s) else _loose_neg(st, "event.customer.age_band", am.group(1))
        raise ParseError(f"age phrasing: {s!r}")
    if re.search(r"entry mode|\bonline\b|point[- ]of[- ]sale|\bpos\b|in[- ]person|in[- ]store|how the card (?:is |was )?used|card[- ]present", s):
        if cmp is not None:
            return _leaf("event.entry_mode", cmp)
        hits = _enum_in(s, ENTRY_WORDS)
        if len(hits) == 1:
            return {"fact": "event.entry_mode", "op": "eq", "value": hits[0]} if not _neg(s) else _loose_neg(st, "event.entry_mode", hits[0])
        raise ParseError(f"entry mode phrasing: {s!r}")

    # ---------------- plain customer numbers
    if re.search(r"account (?:was )?opened|opened the account|account age|age of the account|account is .* days? old|days? since .*open|account has existed|account has been open", s):
        return _need(cmp, "event.customer.account_age_days", s0)
    if re.search(r"last active|inactive|been active|active before|dormant|idle|since (?:the customer|they) (?:was|were) last active|last activity|last used", s):
        return _need(cmp, "event.customer.last_active_days", s0)

    # ---------------- login outcome ('the login failed')
    if re.search(r"\blog(?:-| )?in\b|\blogins?\b|\bsign(?:-| )?in\b", s) and not re.search(r"\d+\s+minutes", s):
        if re.search(r"\bfail(?:ed|s)?\b|unsuccessful|did not succeed|didn't succeed|wrong password|(?:was|is) rejected", s):
            ok = False
        elif re.search(r"\bsucce(?:ss|ssful|ssfully|eded|eds)\b|\bworked\b|went through", s):
            ok = True
        else:
            ok = None
        if ok is not None:
            if cmp is None:
                return {"fact": "event.success", "op": "eq", "value": ok}
            if cmp[0] in ("eq", "neq") and isinstance(cmp[1], bool):
                return {"fact": "event.success", "op": cmp[0], "value": cmp[1] if ok else not cmp[1]}

    # ---------------- event type ('it is a card payment', 'this is a transfer or a bill payment')
    tm = re.fullmatch(r"(?:it|this(?: one| event)?|the (?:event|payment))(?:'s| is| was)(?P<neg> not)?\s+(?P<rest>.+)"
                      r"|(?:it|this) (?P<neg2>isn't|wasn't)\s+(?P<rest2>.+)", s.strip())
    if tm and cmp is None:
        rest = tm.group("rest") or tm.group("rest2")
        typs = types_ordered(rest)
        left = re.sub(rf"\b(?:{_TYPE_ALT})\b", " ", rest)
        left = re.sub(r"\b(?:an?|the|or|and|either|event|one)\b|[,:]", " ", left).strip()
        if typs and not left:
            neg = bool(tm.group("neg") or tm.group("neg2"))
            if len(typs) == 1:
                return {"fact": "event.type", "op": "neq" if neg else "eq", "value": typs[0]}
            return {"fact": "event.type", "op": "not_in" if neg else "in", "value": typs}

    # ---------------- string fields
    table = [
        (r"\bmemo\b|\bnote\b|reference text|description", "event.memo"),
        (r"payee'?s? name|name of the payee|payee is named|payee called|payee name|name on the payee", "event.counterparty.name"),
        (r"payee'?s? bank|bank of the payee|payee banks? (?:with|at)|payee'?s? account is (?:at|with)|sent to (?:an account at )?.*bank", "event.counterparty.bank"),
        (r"payee'?s? account|payee account|account (?:it'?s|it is|the money is) (?:sent|going) to|receiving account", "event.counterparty.account_id"),
        (r"merchant'?s? category|merchant category|merchant sells|kind of merchant|category of the merchant|type of merchant|merchant'?s? type", "event.merchant.category"),
        (r"merchant'?s? country|merchant country|merchant is (?:based|located|registered) in|country of the merchant", "event.merchant.country"),
        (r"\bmerchant\b", "event.merchant.id"),
        (r"\bbiller\b|kind of bill|bill category|type of bill|bill is for|category of the bill", "event.biller_category"),
        (r"\bagent\b", "event.agent_id"),
        (r"\bcard\b", "event.card_id"),
        (r"\bdevice\b", "event.device_id"),
        (r"source country|country (?:it|the money|the remittance) (?:was |is )?(?:sent|came|comes) from|remittance (?:came|comes) from", "event.source_country"),
        (r"salary|employer|who paid", "event.source"),
        (r"(?:customer'?s? )?(?:id|identifier) of the customer|customer'?s? (?:id|identifier)|customer id", "event.customer.id"),
        (r"\bcity\b|\bdistrict\b|\bplace\b|\blocation\b|\bgeo\b|made in|made from|where (?:it|this) (?:was|is) made", "event.geo"),
        (r"account'?s? id|account id|^(?:the |this |their |the customer's )?account\s*\u2218\s*$", "event.account_id"),
    ]
    for pat, fact in table:
        if re.search(pat, s):
            if cmp is None:
                qs = _quotes_in(s, st)
                if len(qs) == 1:
                    if not (fact == "event.geo" and re.search(rf"\bmade (?:in|from|at) {TOK}q:\d+{TOK}\s*$", s)):
                        st.mark_loose(f"{fact} compared to a bare quoted value")
                    return {"fact": fact, "op": "eq", "value": qs[0]}
                raise ParseError(f"{fact} without a comparison: {s!r}")
            return _leaf(fact, cmp)

    # ---------------- event type ("it's an MFS cash-out")
    tm = re.search(r"\b(?:it'?s|it is|this is|is|the event is|the payment is)\s+(?:an?\s+)?(mfs cash[- ]?out|cash[- ]?out|card payment|bill payment|transfer)\b", s)
    if tm and cmp is None:
        typ = types_in(tm.group(1)).pop()
        return {"fact": "event.type", "op": "eq", "value": typ} if not _neg(s) else _loose_neg(st, "event.type", typ)
    if re.search(r"event type|type of (?:the )?event|kind of event", s) and cmp is not None:
        return _leaf("event.type", cmp)

    # ---------------- amount
    if re.search(r"\bamount\b|\bsum\b|\bvalue\b|\btaka\b|\bsends?\b|\bpays?\b|\bpaying\b|\bsending\b", s):
        return _need(cmp, "event.amount", s0)

    # ---------------- the values name the field: 'the customer is one of: elderly, student'
    if cmp is not None and cmp[0] in ("eq", "neq", "in", "not_in"):
        fact = _domain_fact(s, cmp[1])
        if fact:
            return _leaf(fact, cmp)
        # 'the customer is "C-113"': a customer named by its identifier
        vals = cmp[1] if isinstance(cmp[1], list) else [cmp[1]]
        if (re.fullmatch(r"(?:the |this )?customer\s*\u2218\s*", s) and vals
                and all(isinstance(v, str) and v not in ENUMS["segment"] + ENUMS["age_band"] for v in vals)):
            return _leaf("event.customer.id", cmp)

    raise ParseError(f"unrecognised condition: {s!r}")


_DOMAIN_FACTS = [  # (subject words, enum domain, fact)
    (r"(?:the )?customer(?:'s)?|they|the account holder", "segment", "event.customer.segment"),
    (r"(?:the )?customer(?:'s)?|they|the account holder", "age_band", "event.customer.age_band"),
    (r"it|this(?: one| event| payment| transfer)?|the (?:payment|transfer|event)", "rail", "event.rail"),
    (r"it|this(?: one| event| payment)?|the (?:payment|card payment|event)", "entry_mode", "event.entry_mode"),
    (r"it|this(?: one)?|the event", "type", "event.type"),
]


def _domain_fact(s: str, value: Any) -> Optional[str]:
    vals = value if isinstance(value, list) else [value]
    if not vals or not all(isinstance(v, str) for v in vals):
        return None
    subj = s.replace("∘", " ").strip()
    hits = set()
    for subj_re, dom, fact in _DOMAIN_FACTS:
        domain = EVENT_TYPES if dom == "type" else ENUMS[dom]
        if re.fullmatch(subj_re, subj) and all(v in domain for v in vals):
            hits.add(fact)
    return hits.pop() if len(hits) == 1 else None


def _loose_neg(st: _State, fact: str, value: Any) -> dict:
    st.mark_loose(f"negated natural phrasing on {fact}")
    return {"fact": fact, "op": "neq", "value": value}


TAIL_OK = re.compile(
    r"^(?:\s|taka|tk|bdt|minutes?|mins?|ago|days?|times?|hours?|old|before|tonight|now|in|on|at|a|the|dhaka|clock|"
    r"time|of|this|event|one|payment|transfer|it|when|happened|was|made|opened|since|that|"
    + TOK + r"i:(?:inc|exc)" + TOK + r")*$")


def _need(cmp: Optional[tuple], fact: str, s: str) -> dict:
    if cmp is None:
        raise ParseError(f"{fact}: no comparison in {s!r}")
    tail = s.split("∘", 1)[1] if "∘" in s else ""
    if not TAIL_OK.match(tail.strip()):
        raise ParseError(f"{fact}: unexplained words after the comparison: {tail.strip()!r}")
    return _leaf(fact, cmp)


# ----------------------------------------------------------------------------- entry point

def compile_text(text: str, lenient: bool = False) -> tuple[dict, str]:
    """Compile one rule text. Returns (compiled, confidence 'exact'|'loose').

    lenient=True turns an unrecognised leaf into a missing fact instead of failing
    the whole rule (last resort when no LLM is available)."""
    st = _State()
    st.lenient = lenient
    t = _normalise(text)
    t = _mask_quotes(t, st)
    t = _pre(t)
    then, stop, rest = _extract_outcome(t)
    cond = _condition_text(rest)
    cond = _mask_age(cond)
    cond = _mask_structure(cond, st)
    cond = _mask_feature_filters(cond)
    cond = _mask_lists(cond, st)
    cond = _mask_connectives(cond)
    cond = _mask_comparators(cond)
    when = parse_condition(cond, st)
    # every quoted value in the text must have been used somewhere
    used = _values(when)
    for q in st.quotes:
        if q not in used:
            if not lenient:
                raise ParseError(f"quoted value {q!r} not placed")
            st.mark_loose(f"quoted value {q!r} not placed")
    return {"when": when, "then": then, "stop": stop}, ("loose" if st.loose else "exact")


def _pre(t: str) -> str:
    """Rewrites that keep connective words from being read as outcome or split words."""
    t = re.sub(r"\b(these|following|which|that|those|both|all|conditions?|things?|it)\s+(holds?|hold true|holds true)\b",
               r"\1 are true", t)
    t = re.sub(rf"\breset (?:was |is )?(?:done |made |performed |carried out )?(?:by|via|through|using|with)\s+(?={TOK}q:)",
               "reset method is ", t)
    t = re.sub(r"\bcity or district\b", "city", t)
    t = re.sub(r"\blogged in or (?:made |sent )?(?:money )?transfers\b", "logins or transfers", t)
    t = re.sub(r"\b(?:made |sent )?(?:money )?transfers or logged in\b", "transfers or logins", t)
    t = re.sub(r"\b(?:made |sent |did )?transfers or (?:made |did )?(?:mfs )?cash[- ]?outs\b", "transfers or mfs cash-outs", t)
    # a comma before the window phrase belongs to the same feature description
    t = re.sub(r",\s*(?=(?:in|during|over|within) the (?:last |past |previous |preceding )?\d+ minutes)", " ", t)
    t = re.sub(r",\s*(?=(?:is|was|are|were|equals|comes to|totals?|reaches)\s)", " ", t)
    return t


def outcome_of(text: str) -> Optional[tuple[dict, bool]]:
    """Just the outcome (then, stop): fixed vocabulary, so reliable even when the condition is not."""
    st = _State()
    try:
        then, stop, _ = _extract_outcome(_pre(_mask_quotes(_normalise(text), st)))
        return then, stop
    except ParseError:
        return None


def _values(c: Any) -> list:
    out: list = []
    if isinstance(c, dict):
        if "fact" in c:
            v = c.get("value")
            out.extend(v if isinstance(v, list) else [v])
        for k in ("all", "any"):
            for x in c.get(k, []):
                out.extend(_values(x))
        if "not" in c:
            out.extend(_values(c["not"]))
    return out
