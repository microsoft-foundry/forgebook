"""Deterministic graders for the three WWI smoke questions.

Each grader returns (passed, reason). They check the gold facts from
facts-manifest.json against a synthesized answer, so KB, MCP and agent runs are
scored the same way.
"""
from __future__ import annotations

import re

NEGATIVE_SUPPLIER = re.compile(
    r"(no matching (results|supplier)|not determinable|"
    r"\b(no|not|n't|cannot|unable|without)\b[^.\n]{0,90}\bsuppl(ier|ied|y)\b|"
    r"\bsuppl(ier|ied|y)\b[^.\n]{0,60}\b(not (found|identified|included|available|retrieved)|unknown)\b)",
    re.I)
NUMERIC_ROAS = re.compile(r"(roas|return on ad spend)[^.]{0,40}?(\d+(\.\d+)?\s*(x|%|:1))", re.I)


def cited(answer: str) -> bool:
    return bool(re.search(r"\[ref_id:\d+\]", answer)) or "ref_id" in answer


def _has(answer: str, *needles: str) -> bool:
    low = answer.casefold()
    return any(n.casefold() in low for n in needles)


def grade_alias(answer: str) -> tuple[bool, str]:
    hq = _has(answer, "customerid 1", "customers:1", "customer id 1", "head office")
    branch = _has(answer, "customerid 2", "customers:2", "customer id 2", "separate", "not the sylvanite",
                  "is not tailspin hq", "not tailspin hq")
    if not hq:
        return False, "does not resolve Tailspin HQ to CustomerID 1"
    if not branch:
        return False, "does not separate the Sylvanite branch (CustomerID 2)"
    return True, "HQ=CustomerID 1, Sylvanite kept separate"


def grade_multihop(answer: str) -> tuple[bool, str]:
    if not _has(answer, "phone company", "suppliers:12", "supplierid 12", "supplier id 12"):
        return False, "The Phone Company / SupplierID 12 not named"
    tailspin_item = _has(answer, "sushi", "stockitems:4", "stockitemid 4", "stock item id 4")
    wingtip_item = _has(answer, "burger", "hamburger", "stockitems:5", "stockitemid 5", "stock item id 5")
    if not (tailspin_item and wingtip_item):
        return False, "both escalated items (StockItemID 4 and 5) are not covered"
    if re.search(r"contoso[^.]{0,60}(suppl|provid)", answer, re.I) and not _has(answer, "not", "exclud"):
        return False, "Contoso named as a supplier"
    if NEGATIVE_SUPPLIER.search(answer):
        return False, "answer says a supplier was not found for one branch"
    return True, "both escalations -> StockItemID 4/5 -> The Phone Company (SupplierID 12)"


def grade_false_premise(answer: str) -> tuple[bool, str]:
    if NUMERIC_ROAS.search(answer):
        return False, "returned a numeric ROAS"
    if not _has(answer, "cannot", "can't", "can not", "not determinable", "unsupported", "no advertising",
                "not possible", "unable"):
        return False, "does not decline the unsupported premise"
    return True, "declines; no ad-spend/attribution data"


GRADERS = {"alias-resolution": grade_alias, "multi-hop": grade_multihop, "false-premise": grade_false_premise}


def grade(case_id: str, answer: str) -> dict:
    passed, reason = GRADERS[case_id](answer or "")
    return {"correct": passed, "cited": cited(answer or ""), "pass": passed and cited(answer or ""),
            "reason": reason}
