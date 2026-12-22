"""
Council wire schemas + validators (plain Python, no dependency).

What it does: defines and checks the JSON that analysts return (round 1, and round 2 on
the assets they split on) and the chair returns. Why: model output is untrusted input.
Every field is type/range-checked (NaN and infinity rejected), and the chair's shape has
no dollar or share field at all. Under model sizing a chair BUY also carries
`weight_pct`, the % of equity the position should be, which the risk gate clamps to every
cap; otherwise code sizes it from conviction.

An analyst's stances are one object keyed by ticker, not a list: `analyst_schema` and
`debate_schema` describe it as JSON Schema, which the Claude API enforces while the model
writes, so a repeated, invented or missing ticker can't be expressed. In the old list form
Claude sometimes lost its place, repeated a ticker or padded the list with one like
"IWM_PLACEHOLDER_REMOVED", and the answer was rejected (six times from 2026-10-29 to
12-15). The CLIs get the same shape from the prompt alone, and every answer goes through
the validators whichever way it came.

The chair has no JSON Schema on purpose: its trades are a list, a schema-constrained list
may end after its first item (the API docs say so), and a lost trade would pass validation.
No chair answer in that log was rejected.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List

STANCES = ("BUY", "SELL", "HOLD")


class SchemaError(ValueError):
    pass


def _num01(v: Any, where: str) -> float:
    if isinstance(v, bool):
        raise SchemaError(f"{where}: must be a number")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise SchemaError(f"{where}: must be a number")
    if not math.isfinite(f) or not 0.0 <= f <= 1.0:
        raise SchemaError(f"{where}: {v!r} outside 0..1")
    return f


def _text(v: Any, where: str, max_len: int = 600) -> str:
    if not isinstance(v, str) or not v.strip():
        raise SchemaError(f"{where}: must be a non-empty string")
    return v.strip()[:max_len]


def _stances(obj: Any, assets: List[str], extra) -> List[Dict[str, Any]]:
    """One validated row per asset in `assets`, in that order: asset, stance, conviction,
    plus what `extra(row, where)` adds (the text fields, which differ by round)."""
    if not isinstance(obj, dict):
        raise SchemaError("top level must be an object")
    rows = obj.get("assets")
    if not isinstance(rows, dict):
        raise SchemaError("assets must be an object keyed by ticker")
    allowed = set(assets)
    seen: Dict[str, Dict[str, Any]] = {}
    for key, r in rows.items():
        a = key.upper().strip()
        if a not in allowed:
            raise SchemaError(f"assets: unknown asset {a!r} (expected one of {', '.join(assets)})")
        if a in seen:   # "SPY" and "spy": an exact repeat never gets here (extract_json refuses it)
            raise SchemaError(f"assets: duplicate {a}")
        if not isinstance(r, dict):
            raise SchemaError(f"assets.{a} must be an object")
        s = str(r.get("stance", "")).upper().strip()
        if s not in STANCES:
            raise SchemaError(f"assets.{a}: stance must be one of {STANCES}")
        seen[a] = {"asset": a, "stance": s,
                   "conviction": _num01(r.get("conviction"), f"assets.{a}.conviction"),
                   **extra(r, f"assets.{a}")}
    missing = allowed - set(seen)
    if missing:
        raise SchemaError(f"missing stance for {sorted(missing)}")
    return [seen[a] for a in assets]


def analyst_validator(universe: List[str]):
    def validate(obj: Any) -> Dict[str, Any]:
        rows = _stances(obj, universe, lambda r, at: {"thesis": _text(r.get("thesis"), f"{at}.thesis"),
                                                      "key_risk": _text(r.get("key_risk"), f"{at}.key_risk")})
        return {"overall_view": _text(obj.get("overall_view"), "overall_view", 800), "assets": rows}

    return validate


def debate_validator(contested: List[str]):
    """Round 2: a final stance on exactly the contested assets, each with a reply to the
    strongest point against the analyst's round-1 view."""
    def validate(obj: Any) -> Dict[str, Any]:
        return {"assets": _stances(obj, contested, lambda r, at: {"reply": _text(r.get("reply"), f"{at}.reply", 500)})}

    return validate


def _object(properties: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def _stances_schema(assets: List[str]) -> Dict[str, Any]:
    """`assets` as an object with exactly one entry per ticker, each pointing at the one
    `call` definition in `_defs`: the API bills the schema as input, and spelling the entry
    out per ticker more than doubled a prompt."""
    return _object({a: {"$ref": "#/$defs/call"} for a in assets})


def _defs(*texts: str) -> Dict[str, Any]:
    """One asset's call. The API can't enforce number ranges or text lengths, so those stay
    with the validators."""
    return {"call": _object({"stance": {"type": "string", "enum": list(STANCES)},
                             "conviction": {"type": "number"}, **{t: {"type": "string"} for t in texts}})}


def analyst_schema(universe: List[str]) -> Dict[str, Any]:
    """The JSON Schema of an answer `analyst_validator(universe)` accepts."""
    return {**_object({"overall_view": {"type": "string"}, "assets": _stances_schema(universe)}),
            "$defs": _defs("thesis", "key_risk")}


def debate_schema(contested: List[str]) -> Dict[str, Any]:
    """The JSON Schema of an answer `debate_validator(contested)` accepts."""
    return {**_object({"assets": _stances_schema(contested)}), "$defs": _defs("reply")}


def _pct(v: Any, where: str) -> float:
    """A percentage in (0, 100]."""
    if isinstance(v, bool):
        raise SchemaError(f"{where}: must be a number")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise SchemaError(f"{where}: must be a number")
    if not math.isfinite(f) or not 0.0 < f <= 100.0:
        raise SchemaError(f"{where}: {v!r} outside (0, 100]")
    return f


def chair_validator(universe: List[str], max_trades: int, sized: bool = False):
    """`sized`: the chair sizes its BUYs (model sizing), so each needs a weight_pct."""
    allowed = set(universe)

    def validate(obj: Any) -> Dict[str, Any]:
        if not isinstance(obj, dict):
            raise SchemaError("top level must be an object")
        trades = obj.get("trades", [])
        if not isinstance(trades, list):
            raise SchemaError("trades must be a list")
        if len(trades) > max_trades:
            raise SchemaError(f"at most {max_trades} trades")
        out, used = [], set()
        for i, t in enumerate(trades):
            if not isinstance(t, dict):
                raise SchemaError(f"trades[{i}] must be an object")
            if "usd_amount" in t or "quantity" in t:
                raise SchemaError(f"trades[{i}]: no dollar amounts or share counts"
                                  + ("; size a BUY with weight_pct" if sized else "; code sizes trades"))
            action = str(t.get("action", "")).upper().strip()
            a = str(t.get("asset", "")).upper().strip()
            if action not in ("BUY", "SELL"):
                raise SchemaError(f"trades[{i}]: action must be BUY or SELL")
            if a not in allowed:
                raise SchemaError(f"trades[{i}]: unknown asset {a!r}")
            if a in used:
                raise SchemaError(f"trades[{i}]: one trade per asset")
            used.add(a)
            row = {"action": action, "asset": a,
                   "reasoning": _text(t.get("reasoning"), f"trades[{i}].reasoning", 500)}
            if action == "BUY":
                row["conviction"] = _num01(t.get("conviction"), f"trades[{i}].conviction")
                if row["conviction"] == 0:
                    raise SchemaError(f"trades[{i}]: BUY conviction must be > 0")
                if sized:
                    row["weight_pct"] = _pct(t.get("weight_pct"), f"trades[{i}].weight_pct")
            else:
                frac = _num01(t.get("fraction_of_position"), f"trades[{i}].fraction_of_position")
                if frac == 0:
                    raise SchemaError(f"trades[{i}]: fraction_of_position must be > 0")
                row["fraction_of_position"] = frac
            out.append(row)
        dissent = obj.get("dissent_notes", "")
        return {"summary": _text(obj.get("summary"), "summary", 1200),
                "dissent_notes": dissent.strip()[:800] if isinstance(dissent, str) else "",
                "trades": out}

    return validate


def _keyed(assets: List[str]) -> str:
    return f'\n"assets" has exactly one entry per ticker, in this order: {", ".join(assets)}.'


def analyst_shape(universe: List[str]) -> str:
    """The answer's shape as the prompt shows it. The example entry is a ticker that really
    is being asked about, so the prompt never contradicts the schema."""
    return """{
  "overall_view": "2-3 sentences on the market right now",
  "assets": {
    "%s": {"stance": "BUY|SELL|HOLD", "conviction": 0.0-1.0,
     "thesis": "one or two sentences citing the numbers given",
     "key_risk": "the single biggest way this call is wrong"}
  }
}""" % universe[0] + _keyed(universe)


def debate_shape(contested: List[str]) -> str:
    return """{
  "assets": {
    "%s": {"stance": "BUY|SELL|HOLD", "conviction": 0.0-1.0,
     "reply": "the strongest point against your round-1 view, and why it does or doesn't move you"}
  }
}""" % contested[0] + _keyed(contested)


CHAIR_SHAPE = """{
  "summary": "2-4 sentences: what the council concluded and why",
  "dissent_notes": "who disagreed with the decision and their strongest point",
  "trades": [
    {"action": "BUY", "asset": "IEF", "conviction": 0.0-1.0, "reasoning": "one sentence"},
    {"action": "SELL", "asset": "GLD", "fraction_of_position": 0.0-1.0, "reasoning": "one sentence"}
  ]
}"""

CHAIR_SHAPE_SIZED = """{
  "summary": "2-4 sentences: what the council concluded and why",
  "dissent_notes": "who disagreed with the decision and their strongest point",
  "trades": [
    {"action": "BUY", "asset": "IEF", "conviction": 0.0-1.0, "weight_pct": 0-100,
     "reasoning": "one sentence, including why this size"},
    {"action": "SELL", "asset": "GLD", "fraction_of_position": 0.0-1.0, "reasoning": "one sentence"}
  ]
}"""
