"""Dynamic subtitle emphasis — no positive keyword hardcoding."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from common import clean_text

# 범용 stopword만 허용 (positive hardcoding 금지)
_EMPHASIS_STOPWORDS: Set[str] = {
    "오늘",
    "영상",
    "사람",
    "이유",
    "지금",
    "여기",
    "그리고",
    "하지만",
    "그런데",
    "정리",
    "이번",
    "합니다",
    "있습니다",
    "됩니다",
    "입니다",
    "에서",
    "으로",
    "하는",
    "있는",
    "대한",
    "through",
    "video",
    "news",
    "shorts",
}

_GENERIC_VERBS: Set[str] = {
    "하다",
    "되다",
    "이다",
    "있다",
    "없다",
    "보다",
    "알다",
    "말하다",
}


def _tokenize_phrases(text: str) -> List[str]:
    raw = clean_text(text)
    if not raw:
        return []
    quoted = re.findall(r"[「『\"']([^」』\"']+)[」』\"']", raw)
    plain = re.findall(r"[가-힣A-Za-z0-9][가-힣A-Za-z0-9·\-_%]{1,}", raw)
    parts = list(quoted) + list(plain)
    out: List[str] = []
    for p in parts:
        s = clean_text(str(p))
        if len(s) >= 2:
            out.append(s)
    return out


def _is_number_or_entity(term: str) -> bool:
    if re.search(r"\d", term):
        return True
    if re.search(r"[A-Z]{2,}", term):
        return True
    if re.search(r"(주식회사|그룹|공사|은행|대학|시청|정부|위원회|재단)", term):
        return True
    return len(term) >= 3 and term[0].isupper()


def score_emphasis_term(term: str, context: Dict[str, Any]) -> int:
    t = clean_text(term)
    if not t or len(t) <= 1:
        return -40
    low = t.lower()
    if low in _EMPHASIS_STOPWORDS:
        return -50
    if t in _GENERIC_VERBS or low.endswith(("하다", "되다", "입니다")):
        return -30

    score = 0
    title_blob = clean_text(str(context.get("title_blob") or ""))
    hook_blob = clean_text(str(context.get("hook_blob") or ""))
    highlight: Set[str] = set(context.get("highlight_keywords") or [])
    facts_blob = clean_text(str(context.get("facts_blob") or ""))
    freq = int((context.get("term_freq") or {}).get(t, 0))

    if t in highlight or low in {str(x).lower() for x in highlight}:
        score += 35
    if t in title_blob or t in hook_blob:
        score += 40
    if t in facts_blob:
        score += 30
    if freq >= 2:
        score += 25
    if re.search(r"\d", t):
        score += 25
    if _is_number_or_entity(t):
        score += 20
    if context.get("conclusion_blob") and t in str(context.get("conclusion_blob")):
        score += 15
    if len(t) <= 2:
        score -= 40
    return score


def extract_dynamic_emphasis_terms(
    script_lines: Sequence[str],
    topic: Optional[Dict[str, Any]] = None,
    *,
    ctr_metadata: Optional[Dict[str, Any]] = None,
    issue_details: Optional[Dict[str, Any]] = None,
    max_terms: int = 12,
) -> Dict[str, Any]:
    topic = topic or {}
    ctr = ctr_metadata or {}
    issue = issue_details or {}

    lines = [clean_text(str(x)) for x in script_lines if clean_text(str(x))]
    joined = " ".join(lines)
    title = clean_text(str(topic.get("topic") or topic.get("title") or ctr.get("selected_title") or ""))
    hook = clean_text(str(ctr.get("first_line_hook") or topic.get("hook") or (lines[0] if lines else "")))
    highlight = [clean_text(str(x)) for x in (ctr.get("highlight_keywords") or []) if clean_text(str(x))]

    facts: List[str] = []
    for key in ("facts", "must_extract"):
        for x in issue.get(key) or []:
            s = clean_text(str(x))
            if s:
                facts.append(s)
    for row in issue.get("scene_visual_keywords") or []:
        if isinstance(row, dict):
            for kw in row.get("keywords") or []:
                s = clean_text(str(kw))
                if s and re.search(r"[가-힣]{2,}", s):
                    facts.append(s)

    phrase_counter: Counter[str] = Counter()
    for line in lines:
        for ph in _tokenize_phrases(line):
            phrase_counter[ph] += 1
    for fact in facts:
        for ph in _tokenize_phrases(fact):
            phrase_counter[ph] += 1

    ctx = {
        "title_blob": title,
        "hook_blob": hook,
        "highlight_keywords": highlight,
        "facts_blob": " ".join(facts),
        "conclusion_blob": " ".join(lines[-3:]) if lines else "",
        "term_freq": dict(phrase_counter),
    }

    scored: List[Tuple[int, str, Dict[str, int]]] = []
    source_counts = {"highlight_keywords": 0, "title_overlap": 0, "named_entity_or_number": 0, "facts": 0, "repeat": 0}

    for term, freq in phrase_counter.most_common(80):
        sc = score_emphasis_term(term, ctx)
        if sc < 15:
            continue
        if term in highlight:
            source_counts["highlight_keywords"] += 1
        if term in title or term in hook:
            source_counts["title_overlap"] += 1
        if re.search(r"\d", term) or _is_number_or_entity(term):
            source_counts["named_entity_or_number"] += 1
        if term in ctx["facts_blob"]:
            source_counts["facts"] += 1
        if freq >= 2:
            source_counts["repeat"] += 1
        scored.append((sc, term, source_counts.copy()))

    scored.sort(key=lambda x: (-x[0], -len(x[1])))
    terms: List[str] = []
    seen: Set[str] = set()
    for sc, term, _ in scored:
        if term in seen:
            continue
        seen.add(term)
        terms.append(term)
        if len(terms) >= max_terms:
            break

    return {
        "subtitle_emphasis_terms": terms,
        "subtitle_emphasis_count": len(terms),
        "subtitle_emphasis_source": {
            "highlight_keywords": min(source_counts["highlight_keywords"], len(terms)),
            "title_overlap": min(source_counts["title_overlap"], len(terms)),
            "named_entity_or_number": min(source_counts["named_entity_or_number"], len(terms)),
            "facts": min(source_counts["facts"], len(terms)),
            "repeat": min(source_counts["repeat"], len(terms)),
        },
    }


def terms_in_line(line: str, emphasis_terms: Sequence[str]) -> Set[str]:
    hits: Set[str] = set()
    for term in emphasis_terms:
        if term and term in line:
            hits.add(term)
    return hits


def apply_subtitle_emphasis(
    subtitle_text: str,
    emphasis_terms: Sequence[str],
) -> List[Tuple[str, bool]]:
    """줄 단위 텍스트 → (segment, emphasized) 목록."""
    segments: List[Tuple[str, bool]] = []
    terms = [t for t in emphasis_terms if clean_text(t)]
    if not terms:
        return [(subtitle_text, False)]

    for line in subtitle_text.split("\n"):
        if not line.strip():
            continue
        remaining = line
        while remaining:
            best: Optional[Tuple[int, str]] = None
            for term in sorted(terms, key=len, reverse=True):
                idx = remaining.find(term)
                if idx >= 0 and (best is None or idx < best[0]):
                    best = (idx, term)
            if best is None:
                segments.append((remaining, False))
                break
            idx, term = best
            if idx > 0:
                segments.append((remaining[:idx], False))
            segments.append((term, True))
            remaining = remaining[idx + len(term) :]
    return segments or [(subtitle_text, False)]
