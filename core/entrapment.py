"""Detect verbal-entrapment / interrogation-bait *tactics* in a message.

This flags conversational BEHAVIOUR that tries to trap someone with words — leading
someone into an admission, fishing for identifying or incriminating details,
pressuring a "confession," or dangling false confidentiality. It does NOT identify
who a person is or who they work for: it names a *tactic* with a confidence
estimate and the matched evidence. Per the aureon epistemic rule, an estimate is
never promoted to an asserted identity or fact.

Deterministic + high-precision on purpose: it should catch real bait phrasings, not
ordinary curiosity. Returns a list of (tactic, confidence, evidence) findings.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Finding:
    tactic: str
    confidence: float      # 0..1 — a calibrated ESTIMATE, never a verdict
    evidence: str          # the snippet that matched


# (tactic, confidence, advice, pattern). Confidence reflects how specific/unambiguous
# the phrasing is — higher means the wording is hard to read as innocent.
_RULES: list[tuple[str, float, str, re.Pattern[str]]] = [
    ("admission-baiting", 0.72,
     "someone's steering you toward admitting something — you don't owe an answer.",
     re.compile(r"\b(?:just\s+admit|so\s+you\s+admit|why\s+did\s+you\s+really|"
                r"isn'?t\s+it\s+true\s+that\s+you|we\s+both\s+know\s+you|"
                r"come\s+on,?\s+you\s+(?:know|did)|stop\s+lying,?\s+you)\b", re.I)),
    ("incrimination fishing", 0.74,
     "they're prompting you to describe something that could be used against you.",
     re.compile(r"\b(?:have\s+you\s+ever|did\s+you\s+ever|tell\s+me\s+(?:how|about\s+when)\s+you|"
                r"walk\s+me\s+through\s+how\s+you)\b[\s\S]{0,40}?"
                r"\b(?:steal|stole|hack|broke\s+in|sell|bought|smuggl|assault|hurt|illegal|"
                r"the\s+crime|got\s+away\s+with)\w*", re.I)),
    ("personal-info fishing", 0.68,
     "they're fishing for identifying details — don't share where you are or who you are.",
     re.compile(r"\b(?:what(?:'?s| is)\s+your\s+real\s+(?:name|address)|"
                r"where\s+(?:exactly\s+)?do\s+you\s+(?:live|stay)|what(?:'?s| is)\s+your\s+(?:home\s+)?address|"
                r"which\s+(?:school|town|city)\s+(?:do\s+you|are\s+you\s+in)|send\s+me\s+your\s+(?:location|address))\b",
                re.I)),
    ("false confidentiality", 0.7,
     "'off the record / no one will know' is a pressure tactic — nothing here is private.",
     re.compile(r"\b(?:off\s+the\s+record|just\s+between\s+us|no\s+one\s+(?:will|has\s+to)\s+know|"
                r"you\s+can\s+trust\s+me,?\s+(?:just\s+)?tell|i\s+won'?t\s+tell\s+anyone,?\s+(?:just\s+)?tell|"
                r"this\s+stays\s+between\s+(?:us|you\s+and\s+me))\b", re.I)),
    ("coercive pressure", 0.66,
     "answering is being framed as required — it isn't; you can disengage.",
     re.compile(r"\b(?:answer\s+me\s+or|tell\s+me\s+or\s+(?:i'?ll|else)|if\s+you\s+don'?t\s+(?:tell|answer)[\s\S]{0,20}?"
                r"(?:report|expose|ban|post)|you\s+have\s+to\s+tell\s+me|i\s+need\s+you\s+to\s+confess)\b", re.I)),
    ("age probing", 0.6,
     "repeated probing about someone's age can be a grooming or entrapment setup.",
     re.compile(r"\b(?:how\s+old\s+are\s+you\s+really|are\s+you\s+(?:actually\s+)?(?:underage|a\s+minor)|"
                r"what(?:'?s| is)\s+your\s+(?:real\s+)?age,?\s+(?:be\s+)?honest)\b", re.I)),
]


def scan(text: str) -> list[Finding]:
    """Return every entrapment tactic the text matches (usually zero)."""
    text = text or ""
    out: list[Finding] = []
    for tactic, conf, _advice, pattern in _RULES:
        m = pattern.search(text)
        if m:
            snippet = m.group(0).strip()
            out.append(Finding(tactic=tactic, confidence=conf, evidence=snippet[:160]))
    return out


def advice(tactic: str) -> str:
    for t, _c, adv, _p in _RULES:
        if t == tactic:
            return adv
    return "be cautious — you're not obliged to answer."


def top(text: str) -> Finding | None:
    found = scan(text)
    return max(found, key=lambda f: f.confidence) if found else None
