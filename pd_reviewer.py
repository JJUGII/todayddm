# -*- coding: utf-8 -*-
"""AI PD 검수 — 대본·기획 휴리스틱 검수.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Patch #81-A (2026-06-07) — 데이터·전문가 기반 PD 점수표 리팩토링
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

배경: 기존 휴리스틱(첫 문장 8~58자, 뉴스체 -14, asset_ready -18 등)이
  자체 추정이라 외부 검증 부족. deep-research(105 agents) 검증 결과 반영.

검증된 사실 (high confidence):
  1) 첫 2~3초 = swipe 결정 구간. 이탈 50~60% 발생
     → YouTube Korea 공식 / Esquire Korea / Opus.pro
  2) hook-early + climax-last = 한국 정보 쇼츠 캐논
     → Esquire Korea (창작자 "오!모") / Brunch
  3) YouTube 알고리즘이 AVD + APV 둘 다 공식 랭킹 시그널
     → support.google.com/youtube/answer/11914225
  4) retention 70%+ healthy, <50% 구조적 문제
     → humbleandbrag / Socialinsider 2025
  5) retention 벤치마크는 "비슷한 길이끼리 상대 비교"
     → YouTube 분석도구 내장 + Shortimize

탈락 (refuted ≥2-vote):
  ✗ "3~5초 정확한 hook 구간"
  ✗ "15s = 3 hook + 10 body + 2 CTA" 템플릿
  ✗ "훅은 질문/충격 사실이어야"
  ✗ "0.5초 안에 이해돼야"

새 점수표 (시작 70, 통과 50):
  HOOK_STRENGTH       -25 ~ 0  첫 문장 hook 신호(질문/숫자/놀라움/단정) 부재
  CLIMAX_LAST         -15 ~ 0  마지막 1~2 문장에 reveal/관전 포인트 부재
  TITLE_HOOK_OVERLAP  -10 ~ 0  제목 키워드가 첫 문장에 없음
  TOPIC_DENSITY       -10 ~ 0  토픽 키워드가 본문에 2개 미만
  LENGTH_FIT          -10 ~ 0  첫 문장이 60자 초과 (3초 내 못 읽음)
  뉴스체              -6       (기존 -14에서 약화 — 정보 쇼츠는 약간 OK)
  meta 발화           -25 FATAL "기사 본문을 보내주세요" 등 (즉시 swipe)
  topic 부정          -25 FATAL "확인되지 않습니다" 등 (즉시 swipe)
  risk_level high     -25 FATAL
  copyright high      -20 FATAL

삭제:
  ✗ asset_ready_score -18 ~ -8  (broll 차단 패치로 자료 부족이 정상 상태)
  ✗ comment_trigger -6           (simple 모드에서 토픽에 없음)
  ✗ retention_device -5          (위와 동일)

기존 60 threshold → .env PD_PASS_THRESHOLD=50 유지 (#80에서 결정)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

from common import clean_text


class PDReviewBlock(Exception):
    """PD 검수에서 제작을 중단할 때. review 페이로드는 .review에 담깁니다."""

    def __init__(self, review: Dict[str, Any]):
        self.review = review
        msg = str(review.get("block_reason") or "pd_review_block")
        super().__init__(msg)


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _script_lines(script_data: Dict[str, Any]) -> List[str]:
    lines = script_data.get("script_lines")
    if isinstance(lines, list) and lines:
        return [clean_text(str(x)) for x in lines if clean_text(str(x))][:14]
    text = clean_text(str(script_data.get("full_text", "") or ""))
    if not text:
        return []
    chunks = [x.strip() for x in re.split(r"(?<=[.!?。！？요다까죠])\s+", text) if x.strip()]
    return chunks[:14] if chunks else [text[:120]]


# ─── Patch #81-A: hook strength 측정 (Esquire Korea + YT 공식 ──
# 첫 문장이 swipe 막을 신호 — 5가지 중 하나라도 있으면 OK
_HOOK_QUESTION_RE = re.compile(r"[?？]\s*$|^(왜|어떻게|뭐|무엇|어디|언제|누가|얼마)")
_HOOK_NUMBER_RE = re.compile(r"\d")  # 숫자 — 가장 강력한 hook 신호
_HOOK_SURPRISE_WORDS = (
    "사실은", "사실", "진짜", "정말", "놀라운", "놀랍", "충격", "충격적",
    "의외로", "의외", "결국", "알고", "몰랐", "비밀", "이유는", "왜냐",
    "이게", "이거", "이건", "이건요", "지금", "방금", "이번",
)
_HOOK_DECLARATIVE_WORDS = (
    "입니다", "이에요", "예요", "있어요", "있습니다", "됐어요", "됐습니다",
    "보였습니다", "확인됐", "공개됐", "발표됐", "터졌",
)


def _hook_strength_score(first: str) -> int:
    """0(매우 약함) ~ 4(매우 강함) 반환. ≥2이면 통과로 본다."""
    if not first:
        return 0
    s = 0
    if _HOOK_QUESTION_RE.search(first):
        s += 2  # 질문 hook (YT 공식 권장)
    if _HOOK_NUMBER_RE.search(first):
        s += 2  # 숫자 = 가장 강력한 hook
    if any(w in first for w in _HOOK_SURPRISE_WORDS):
        s += 1  # 놀라움 어휘
    if any(first.endswith(w) or first.endswith(w + ".") for w in _HOOK_DECLARATIVE_WORDS):
        s += 1  # 단정 종결
    return min(4, s)


# ─── Patch #81-A: climax-last 측정 (Esquire Korea, Brunch ──
# 마지막 1~2문장에 reveal/관전 포인트/시사점이 있어야 retention 유지
_CLIMAX_WORDS = (
    "결국", "결론", "핵심은", "핵심", "포인트는", "포인트", "관전", "주목",
    "앞으로", "이제", "주의", "기대", "예상", "전망", "가능성", "변수",
    "의미", "메시지", "교훈", "시사점", "방향",
    "달라집니다", "바뀝니다", "달라질", "바뀔",
    "주의해야", "확인해야", "기억해야", "알아둬",
)


def _climax_last_score(lines: List[str]) -> int:
    """마지막 2 문장 중 climax 신호. 0(없음) ~ 2(강함)."""
    if not lines:
        return 0
    tail = " ".join(lines[-2:]) if len(lines) >= 2 else lines[-1]
    s = 0
    if any(w in tail for w in _CLIMAX_WORDS):
        s += 2
    # 숫자나 명확한 단정이 마지막에 있어도 인정
    if _HOOK_NUMBER_RE.search(tail):
        s += 1
    return min(2, s)


# ─── Patch #81-A: 메타 발화 / 토픽 부정 = FATAL ──
# 단 한 줄만 있어도 시청자가 즉시 swipe. PD 단계에서 무조건 차단.
_META_TALK_PATTERNS = (
    "기사 본문을 보내", "원본을 보내", "자료를 보내",
    "제공된 자료", "제공된 기사", "제공된 토픽", "제공된 정보",
    "위에서 언급", "앞서 말씀", "다음 기사를", "다음 자료를",
    "참고 자료에는", "참고 기사에는",
)
_TOPIC_DENIAL_PATTERNS = (
    "확인되지 않", "확인할 수 없", "확인된 정보가 없", "근거가 부족",
    "정보가 부족", "자료가 부족", "사실 확인 불가",
)
# Patch #72에서 발견한 위키·CAPTCHA 메타 노출 = 무조건 차단
_META_LEAK_PATTERNS = (
    "나무위키", "위키백과", "위키피디아", "CC BY-NC-SA", "CC BY", "CC0",
    "reCAPTCHA", "hCaptcha", "캡차", "라이선스 정보", "저작권 표시",
    "공개 문서에는", "공개 문서에서는", "공개 문서를 보면",
    "온라인 자료 기반", "표기가 함께 보입니다",
)


def _topic_keywords(topic: Dict[str, Any]) -> List[str]:
    """토픽에서 must_keywords 추출 — 본문 등장 검증용."""
    out: List[str] = []
    for k in ("must_keywords", "topic_keywords", "keywords"):
        v = topic.get(k)
        if isinstance(v, list):
            out.extend(str(x).strip() for x in v if str(x).strip())
    # topic 문자열에서도 한글 명사 추출
    tp = str(topic.get("topic", "") or "")
    if tp:
        out.extend(re.findall(r"[가-힣]{2,}", tp))
    # 중복 제거 (순서 유지)
    seen = set()
    uniq = []
    for k in out:
        kl = k.lower()
        if kl not in seen and len(k) >= 2:
            seen.add(kl)
            uniq.append(k)
    return uniq[:10]


def critique_video_plan(
    topic: Dict[str, Any],
    script_data: Dict[str, Any],
    ctr_pack: Dict[str, Any],
    asset_preflight: Dict[str, Any],
    monetization: Optional[Dict[str, Any]] = None,
    success_prediction: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """대본 생성 후·렌더 전 PD 검수 (Patch #81-A 데이터 기반 점수표)."""
    fatal: List[str] = []
    warnings: List[str] = []
    lines = _script_lines(script_data)
    first = lines[0] if lines else ""
    full = " ".join(lines)
    title = str(
        (ctr_pack or {}).get("main_title")
        or (ctr_pack or {}).get("selected_title")
        or topic.get("topic", "")
        or ""
    )

    # Patch #81-A: 시작 70점 (기존 78에서 낮춤 — 더 합리적 분포)
    pd_score = 70
    hook_suggestion = ""
    title_suggestion = ""
    first_line_suggestion = ""
    ending_suggestion = ""
    visual_keywords: List[str] = []

    # ─── (1) HOOK_STRENGTH (검증된 high-conf 항목) ─────────────────
    # 첫 2~3초가 swipe 결정 — 첫 문장에 질문·숫자·놀라움·단정 중 하나 있어야
    hook_score = _hook_strength_score(first)
    if hook_score == 0:
        pd_score -= 25
        hook_suggestion = (
            "첫 문장에 swipe 차단 신호 부재. 질문(?), 숫자, 놀라움 어휘"
            "(사실은/의외로/알고/충격), 단정 종결(입니다/됐어요) 중 하나 필수."
        )
    elif hook_score == 1:
        pd_score -= 12
        hook_suggestion = "첫 문장 hook이 약함. 숫자나 질문을 추가하면 retention 상승."
    # hook_score ≥ 2 → 감점 없음

    # ─── (2) CLIMAX_LAST (검증된 med-conf, 한국 정보 쇼츠 캐논) ──
    climax_score = _climax_last_score(lines)
    if climax_score == 0:
        pd_score -= 15
        ending_suggestion = (
            "마지막 1~2문장에 reveal/관전 포인트/시사점 부재. "
            "끝까지 본 시청자가 얻어갈 것을 명시(예: '핵심은…', '앞으로는…')."
        )
    elif climax_score == 1:
        pd_score -= 6

    # ─── (3) TITLE_HOOK_OVERLAP (CTR ↔ retention 일관성) ─────────
    if title and first:
        tset = set(re.findall(r"[가-힣]{2,}", title)) | set(
            re.findall(r"[A-Za-z]{3,}", title.lower())
        )
        fset = set(re.findall(r"[가-힣]{2,}", first)) | set(
            re.findall(r"[A-Za-z]{3,}", first.lower())
        )
        overlap = len(tset & fset)
        if overlap < 1 and title[:4] not in first and first[:4] not in title:
            pd_score -= 10
            title_suggestion = (
                "제목 핵심 키워드 1개 이상이 첫 문장에 등장해야 CTR-retention 일치."
            )

    # ─── (4) TOPIC_DENSITY (자체 통계 — 검증된 fail 패턴) ──
    must_kws = _topic_keywords(topic)
    if must_kws and full:
        hit_count = sum(1 for kw in must_kws if kw in full)
        if hit_count == 0:
            pd_score -= 10
            warnings.append(f"topic_density=0 (must_keywords {must_kws[:3]} 본문 등장 없음)")
        elif hit_count == 1:
            pd_score -= 5
            warnings.append(f"topic_density=1 (must_keywords 부족)")

    # ─── (5) LENGTH_FIT (3초 내 읽힘) ───────────────────────────
    if len(first) > 60:
        pd_score -= 10
        first_line_suggestion = (
            "첫 줄이 60자 초과 — 3초 안에 못 읽힘. 2줄로 쪼개거나 30~50자로 줄이세요."
        )

    # ─── (6) 뉴스체 (기존 -14 → -6 약화) ─────────────────────────
    # deep-research 결과: 뉴스체 자체 감점은 외부 근거 없음.
    # 정보 쇼츠는 약간의 뉴스체가 오히려 신뢰감 줌. 강한 표현만 약하게 감점.
    news_hits = ["기자입니다", "보도에 따르면", "라고 전해졌", "관계자는"]
    if any(h in first for h in news_hits):
        pd_score -= 6
        first_line_suggestion = first_line_suggestion or (
            "강한 뉴스 전달체는 swipe 유발 — 친구에게 말 거는 톤으로 바꾸세요."
        )

    # ─── (FATAL 1) 메타 발화 = 즉시 차단 ──────────────────────────
    for pat in _META_TALK_PATTERNS:
        if pat in full:
            fatal.append(f"메타 발화 검출: '{pat}' — 시청자가 즉시 swipe")
            pd_score -= 25
            break

    # ─── (FATAL 2) 토픽 부정 = 즉시 차단 ──────────────────────────
    for pat in _TOPIC_DENIAL_PATTERNS:
        if pat in full:
            fatal.append(f"토픽 부정 검출: '{pat}' — 시청자가 즉시 swipe")
            pd_score -= 25
            break

    # ─── (FATAL 3) 위키·CAPTCHA 메타 노출 (Patch #72 확장) ─────────
    for pat in _META_LEAK_PATTERNS:
        if pat in full:
            fatal.append(f"크롤링 메타 노출: '{pat}' — 시청자 즉시 swipe")
            pd_score -= 25
            break

    # ─── (FATAL 4) risk_level / copyright ─────────────────────────
    risk = str(topic.get("risk_level", "medium") or "medium").lower()
    if risk in {"high", "critical"}:
        fatal.append(f"risk_level={risk} — PD 검수상 제작 보류")
        pd_score -= 25

    copyright_risk = str(topic.get("copyright_risk") or "low").lower()
    if copyright_risk in {"high", "blocked", "fatal"}:
        fatal.append(f"copyright_risk={copyright_risk} — 저작권 위험으로 제작 보류")
        pd_score -= 20

    # ─── 실인물·이벤트 footage 부재 (visual_substitution 메타용, fatal X) ─
    needs_face = bool(topic.get("needs_exact_person_footage"))
    needs_exact_event = bool(topic.get("needs_exact_event_footage"))
    yt_c = _int(asset_preflight.get("youtube_candidates_count"), 0)
    real_person_required = needs_face
    youtube_aroll_available = yt_c >= 1
    visual_substitution_mode = "none"
    pd_warning_real_person_aroll_missing = False

    if needs_exact_event and yt_c < 1:
        # 사건 현장 영상 필수인데 없으면 차단 유지 (한국 채널 정책상 위험)
        fatal.append("사건 현장 영상 필수인데 YouTube 소스 후보가 없음")
        pd_score -= 18
    elif needs_face and yt_c < 1:
        pd_warning_real_person_aroll_missing = True
        visual_substitution_mode = NEWS_GENERIC_SUBSTITUTION_MODE
        warnings.append(REAL_PERSON_VISUAL_WARNING)
        # ─── Patch #83-A (2026-06-07) ──────────────────────────────
        # 사용자 피드백: "김연경 똥볼처리 영상에 진짜 똥볼 클립이 없으면 의미 없음".
        # 기존: -8 (Patch #81-A에서 0으로 완화) — generic 화면으로 통과.
        # 변경: 실인물 토픽인데 YouTube 후보 0개면 영상 자체 폐기 (FATAL).
        # 시청자는 generic 검정/광장 화면 보고 즉시 swipe — 영상 만들 의미 없음.
        # ──────────────────────────────────────────────────────────
        fatal.append(
            "실인물 토픽인데 YouTube 후보 0개 — generic 화면으로는 시청자 즉시 swipe. "
            "검색 쿼리 재작성 또는 다른 토픽 선택 권장."
        )
        pd_score -= 25

    # ─── monetization / success (경고만, 점수 반영 X) ────────────
    mon = monetization if isinstance(monetization, dict) else {}
    ms = _int(mon.get("monetization_score"), 0)
    if ms and ms < 38:
        warnings.append(f"monetization_score 낮음({ms}) — CTA·정보형 각도 보강 검토")

    sp = success_prediction if isinstance(success_prediction, dict) else {}
    prob = _float(sp.get("success_probability"), 0.55)
    if prob < 0.42:
        warnings.append(f"success_probability 낮음({prob:.2f}) — 소재·훅 재점검")

    # ─── visual 키워드 제안 (참고용) ───────────────────────────
    for k in ("visual_search_queries", "real_scene_search_queries"):
        v = topic.get(k)
        if isinstance(v, list):
            visual_keywords.extend([str(x) for x in v[:4] if str(x).strip()])
    visual_keywords = visual_keywords[:8]

    pd_score = max(0, min(100, pd_score))
    has_fatal = bool(fatal)

    # Patch #80: PD 통과 기준 환경변수 (기본 50)
    try:
        _PD_THRESHOLD = int(os.getenv("PD_PASS_THRESHOLD", "50"))
    except Exception:
        _PD_THRESHOLD = 50
    pass_to_make = (pd_score >= _PD_THRESHOLD) and not has_fatal

    if has_fatal:
        final_decision = "skip"
    elif pd_score < _PD_THRESHOLD:
        final_decision = "rewrite"
    else:
        final_decision = "make"

    if pd_score < _PD_THRESHOLD and not hook_suggestion:
        hook_suggestion = "훅 강도를 올리기 위해 첫 2초에 결론·숫자·질문 중 하나를 배치하세요."

    review = {
        "pd_score": int(pd_score),
        "pass_to_make": bool(pass_to_make),
        "fatal_issues": fatal[:12],
        "warnings": warnings[:16],
        "rewrite_suggestions": {
            "hook": hook_suggestion,
            "title": title_suggestion,
            "first_line": first_line_suggestion or hook_suggestion,
            "ending": ending_suggestion,
            "visual_keywords": visual_keywords,
        },
        "final_decision": final_decision,
        "real_person_required": bool(real_person_required),
        "youtube_aroll_available": bool(youtube_aroll_available),
        "visual_substitution_mode": visual_substitution_mode,
        "pd_warning_real_person_aroll_missing": bool(pd_warning_real_person_aroll_missing),
        # Patch #81-A: 분석 메타 노출 (디버그·튜닝용)
        "_pd_analysis": {
            "hook_strength": hook_score,
            "climax_last": climax_score,
            "first_line_len": len(first),
            "topic_keywords_hit": sum(1 for kw in must_kws if kw in full) if must_kws else None,
            "topic_keywords": must_kws[:5],
        },
    }
    if has_fatal or pd_score < _PD_THRESHOLD:
        review["block_reason"] = "fatal" if has_fatal else f"pd_score_below_{_PD_THRESHOLD}"
    return review


REAL_PERSON_VISUAL_WARNING = "실인물 A-roll 없음: 뉴스형 대체 화면으로 제작됨"
NEWS_GENERIC_SUBSTITUTION_MODE = "news_generic_replacement"


def stamp_visual_substitution_meta(target: Dict[str, Any], review: Dict[str, Any]) -> None:
    """Copy PD visual substitution fields onto candidate/visual_assets dict."""
    target["real_person_required"] = bool(review.get("real_person_required"))
    target["youtube_aroll_available"] = bool(review.get("youtube_aroll_available"))
    target["visual_substitution_mode"] = str(review.get("visual_substitution_mode") or "none")
    target["pd_warning_real_person_aroll_missing"] = bool(
        review.get("pd_warning_real_person_aroll_missing")
    )


def pd_review_should_block(review: Dict[str, Any], *, force_pd_review: bool) -> bool:
    if force_pd_review:
        return False
    if review.get("fatal_issues"):
        return True
    # Patch #81-A: hard-coded 60 → env 동기화 (위 _PD_THRESHOLD와 일관)
    try:
        threshold = int(os.getenv("PD_PASS_THRESHOLD", "50"))
    except Exception:
        threshold = 50
    if int(review.get("pd_score", 0) or 0) < threshold:
        return True
    return not bool(review.get("pass_to_make", True))
