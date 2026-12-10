"""Render compiled conditions back to text: plain (for /compile) or with live values (for explanations)."""
from __future__ import annotations

import json
from typing import Any, Optional

from .facts import MISSING, FactContext, eval_cond

OPS = {"eq": "=", "neq": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<=", "in": "in",
       "not_in": "not in", "contains_any": "contains any of", "is_missing": "is missing"}


def _v(x: Any) -> str:
    if x is MISSING or x is None:
        return "null"
    return json.dumps(x, ensure_ascii=False)


def render(cond: Any, ctx: Optional[FactContext] = None) -> str:
    """With ctx every leaf shows the value it read and whether it held: [f.x=3 >= 2 ✓]."""
    if not isinstance(cond, dict):
        return "?"
    for key, word, empty in (("all", " AND ", "TRUE"), ("any", " OR ", "FALSE")):
        if key in cond:
            parts = [render(c, ctx) for c in cond[key]]
            return "(" + word.join(parts) + ")" if parts else empty
    if "not" in cond:
        return "NOT " + render(cond["not"], ctx)
    fact, op = cond.get("fact"), cond.get("op")
    rhs = "" if op == "is_missing" else " " + _v(cond.get("value"))
    if ctx is None:
        return f"{fact} {OPS.get(op, op)}{rhs}"
    mark = "yes" if eval_cond(cond, ctx) else "no"
    return f"[{fact}={_v(ctx.get(fact))} {OPS.get(op, op)}{rhs}: {mark}]"
