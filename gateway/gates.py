"""Pure security gates, kept separate so their behavior is unit-testable."""
from __future__ import annotations

import hmac


def validation_status(confidence: float, reproduced: bool, threshold: float = 0.85) -> str:
    if not 0.0 <= confidence <= 1.0:
        raise ValueError("confidence must be between 0 and 1")
    return "validated" if reproduced and confidence >= threshold else "needs_review"


def approval_allowed(run: dict, findings: list[dict], challenge: str, chat_id: str) -> bool:
    if run.get("status") != "awaiting_approval":
        return False
    if not hmac.compare_digest(str(run.get("chat_id")), str(chat_id)):
        return False
    expected = str(run.get("approval_challenge") or "")
    if not expected or not hmac.compare_digest(expected, challenge):
        return False
    return bool(findings) and all(
        f.get("status") == "validated"
        and f.get("confidence") is not None
        and float(f["confidence"]) >= 0.85
        and f.get("report") is not None
        for f in findings
    )
