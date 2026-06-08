# -*- coding: utf-8 -*-
"""트렌드 후보 topic clustering / 중복 제거 (rule-based + fuzzy similarity)."""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

from common import clean_text

DEFAULT_CLUSTER_SIM = int(os.getenv("TOPIC_CLUSTER_SIM_THRESHOLD", "80") or "80")
DEFAULT_CLUSTER_MIN_KW = int(os.getenv("TOPIC_CLUSTER_MIN_KEYWORD_OVERLAP", "2") or "2")

try:
    from rapidfuzz import fuzz as _fuzz
except ImportError:
    import difflib

    class _fuzz:  # type: ignore[no-redef]
        @staticmethod
        def ratio(a: str, b: str) -> float:
            if not a or not b:
                return 0.0
            return difflib.SequenceMatcher(None, a, b).ratio() * 100.0

        @staticmethod
        def token_set_ratio(a: str, b: str) -> float:
            sa = set(re.findall(r"[가-힣]{2,}|[a-z0-9]{2,}", (a or "").lower()))
            sb = set(re.findall(r"[가-힣]{2,}|[a-z0-9]{2,}", (b or "").lower()))
            if not sa or not sb:
                return _fuzz.ratio(a, b)
            inter = len(sa & sb)
            uni = len(sa | sb)
            return 100.0 * inter / max(1, uni)


_WEAK_SUFFIXES = (
    "논란",
    "사과",
    "반응",
    "속보",
    "긴급",
    "화제",
    "이슈",
    "정리",
    "후속",
    "입장",
    "발표",
    "관련",
    "최신",
    "현황",
)

_STOP = frozenset(
    {
        "오늘", "지금", "영상", "쇼츠", "뉴스", "한국", "관련", "이번", "그의", "그녀의",
        "대한", "위해", "통해", "있다", "없다", "되는", "합니다", "이라는",
    }
)


def normalize_topic_for_match(title: str, *, strip_weak_suffix: bool = True) -> str:
    s = clean_text(str(title or ""))
    s = re.sub(r"[\s\W_]+", " ", s, flags=re.UNICODE).strip().lower()
    s = re.sub(r"[의은는이가을를에서도만까지]", "", s)
    if strip_weak_suffix:
        for suf in _WEAK_SUFFIXES:
            if s.endswith(suf) and len(s) > len(suf) + 2:
                s = s[: -len(suf)].strip()
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _topic_blob(c: Dict[str, Any]) -> str:
    parts = [
        str(c.get("topic", "") or ""),
        str(c.get("hook", "") or ""),
        str(c.get("why_hot", "") or ""),
        str(c.get("freshness_reason", "") or ""),
        str(c.get("platform_signal", "") or ""),
    ]
    return clean_text(" ".join(parts))


def extract_keywords(c: Dict[str, Any], *, limit: int = 24) -> Set[str]:
    blob = _topic_blob(c)
    toks = re.findall(r"[가-힣]{2,}|[a-z]{2,}|\d{2,}", blob.lower())
    out: Set[str] = set()
    for t in toks:
        if t in _STOP or len(t) < 2:
            continue
        out.add(t)
        if len(out) >= limit:
            break
    return out


def _domain_from_text(text: str) -> str:
    for m in re.finditer(r"https?://[^\s)\]}>\"']+", text):
        try:
            host = (urlparse(m.group(0)).hostname or "").lower()
            if host.startswith("www."):
                host = host[4:]
            return host
        except Exception:
            continue
    return ""


def domain_hint(c: Dict[str, Any]) -> str:
    return _domain_from_text(_topic_blob(c))


def title_similarities(a: str, b: str) -> Tuple[float, float]:
    na = normalize_topic_for_match(a)
    nb = normalize_topic_for_match(b)
    if not na or not nb:
        return 0.0, 0.0
    return float(_fuzz.ratio(na, nb)), float(_fuzz.token_set_ratio(na, nb))


def should_merge_topics(
    c1: Dict[str, Any],
    c2: Dict[str, Any],
    *,
    sim_threshold: int = DEFAULT_CLUSTER_SIM,
    min_kw_overlap: int = DEFAULT_CLUSTER_MIN_KW,
) -> bool:
    t1 = str(c1.get("topic", "") or "")
    t2 = str(c2.get("topic", "") or "")
    r1, r2 = title_similarities(t1, t2)
    mx = max(r1, r2)
    k1, k2 = extract_keywords(c1), extract_keywords(c2)
    overlap = len(k1 & k2)
    if overlap >= min_kw_overlap:
        return True
    if mx >= float(sim_threshold):
        return True
    d1, d2 = domain_hint(c1), domain_hint(c2)
    if d1 and d2 and d1 == d2 and mx >= 65.0:
        return True
    return False


def infer_topic_bucket(c: Dict[str, Any]) -> str:
    blob = _topic_blob(c).lower()
    rules: List[Tuple[str, Tuple[str, ...]]] = [
        ("politics", ("대통령", "국회", "정당", "선거", "장관", "정부", "국힘", "민주", "오세훈", "시장", "국정")),
        ("celebrity", ("연예", "배우", "가수", "아이돌", "협박")),
        ("china", ("중국", "대만", "홍콩", "베이징", "상하이", "중국인")),
        ("ai", ("ai", "gpt", "챗봇", "딥페이크", "오픈ai", "생성형")),
        ("accident", ("사고", "추락", "화재", "폭발", "사망", "부상", "응급")),
        ("economy", ("주식", "코스피", "금리", "환율", "부동산", "경제", "물가")),
    ]
    for label, keys in rules:
        if any(k in blob for k in keys):
            return label
    return "other"


def _mon_score(c: Dict[str, Any]) -> int:
    m = c.get("monetization")
    if isinstance(m, dict):
        return int(m.get("monetization_score", 0) or 0)
    return 0


def rep_rank_tuple(c: Dict[str, Any]) -> Tuple[int, int, int, int, int]:
    """대표 선정용: (total, source_proxy, monetization, freshness, production_proxy) — 전부 높을수록 우선."""
    ts = int(c.get("total_score", 0) or 0)
    ym = int(c.get("youtube_metric_score", 0) or 0)
    rs = int(c.get("resource_score", 0) or 0)
    src = ym + rs
    ms = _mon_score(c)
    fs = int(c.get("freshness_score", 0) or 0)
    prod = 1 if bool(c.get("stock_friendly", True)) and not bool(c.get("needs_exact_person_footage")) else 0
    return (ts, src, ms, fs, prod)


def pick_cluster_rep(cluster: List[Dict[str, Any]]) -> Dict[str, Any]:
    return max(cluster, key=rep_rank_tuple)


def diversity_ordered(cands: List[Dict[str, Any]], *, penalty: int = 14) -> List[Dict[str, Any]]:
    """같은 bucket 연속 시 가상 감점 greedy 순서."""
    rem = sorted(cands, key=rep_rank_tuple, reverse=True)
    out: List[Dict[str, Any]] = []
    last_b = ""
    while rem:
        best_i = 0
        best_key: Optional[Tuple[int, int, int, int, int]] = None
        for i, c in enumerate(rem):
            b = infer_topic_bucket(c)
            t = rep_rank_tuple(c)
            adj0 = t[0] - (penalty if b == last_b and out else 0)
            key = (adj0, t[1], t[2], t[3], t[4])
            if best_key is None or key > best_key:
                best_key = key
                best_i = i
        c = rem.pop(best_i)
        out.append(c)
        last_b = infer_topic_bucket(c)
    return out


def _fill_from_pool(selected: List[Dict[str, Any]], pool: List[Dict[str, Any]], target: int) -> List[Dict[str, Any]]:
    sel = list(selected)
    if len(sel) >= target:
        return sel[:target]
    sel_ids = {id(x) for x in sel}
    for c in pool:
        if len(sel) >= target:
            break
        if id(c) in sel_ids:
            continue
        if any(should_merge_topics(c, s) for s in sel):
            continue
        sel.append(c)
        sel_ids.add(id(c))
    return sel[:target]


def cluster_and_dedupe_candidates(
    candidates: List[Dict[str, Any]],
    *,
    target_count: int = 20,
    sim_threshold: int = DEFAULT_CLUSTER_SIM,
    min_kw_overlap: int = DEFAULT_CLUSTER_MIN_KW,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    점수 내림차순으로 greedy 클러스터 → 클러스터당 대표 1개 → diversity 순 → target까지 채움.
    """
    pool = sorted(candidates, key=lambda x: int(x.get("total_score", 0) or 0), reverse=True)
    if not pool:
        return [], {"before": 0, "after": 0, "clusters": 0, "merged": 0}

    clusters: List[List[Dict[str, Any]]] = []
    for c in pool:
        placed = False
        for cl in clusters:
            rep = pick_cluster_rep(cl)
            if should_merge_topics(c, rep, sim_threshold=sim_threshold, min_kw_overlap=min_kw_overlap):
                cl.append(c)
                placed = True
                break
        if not placed:
            clusters.append([c])

    reps = [pick_cluster_rep(cl) for cl in clusters]
    reps = diversity_ordered(reps)
    merged = len(pool) - len(reps)
    filled = _fill_from_pool(reps, pool, target_count)
    stats = {
        "before": len(pool),
        "clusters": len(clusters),
        "merged": merged,
        "after": len(filled),
        "target": target_count,
    }
    return filled, stats


def format_clusters_debug(
    candidates: List[Dict[str, Any]],
    *,
    sim_threshold: int = DEFAULT_CLUSTER_SIM,
    min_kw_overlap: int = DEFAULT_CLUSTER_MIN_KW,
) -> str:
    pool = sorted(candidates, key=lambda x: int(x.get("total_score", 0) or 0), reverse=True)
    clusters: List[List[Dict[str, Any]]] = []
    for c in pool:
        placed = False
        for cl in clusters:
            rep = pick_cluster_rep(cl)
            if should_merge_topics(c, rep, sim_threshold=sim_threshold, min_kw_overlap=min_kw_overlap):
                cl.append(c)
                placed = True
                break
        if not placed:
            clusters.append([c])

    lines: List[str] = []
    for i, cl in enumerate(clusters, 1):
        lines.append(f"[cluster {i}]")
        for c in cl:
            lines.append(f"  - {str(c.get('topic', '') or '')[:80]}")
        rep = pick_cluster_rep(cl)
        lines.append("대표:")
        lines.append(f"  * {str(rep.get('topic', '') or '')[:80]}")
        lines.append("")
    lines.append(f"총 클러스터: {len(clusters)} / 입력 후보: {len(pool)}")
    return "\n".join(lines).strip()
