from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from common import clean_text

AskJsonFn = Callable[..., Dict[str, Any]]

PARTICLE_ENDINGS: Tuple[str, ...] = (
    # 순수 격조사 — 줄 끝에 오면 미완결로 본다
    "은",
    "는",
    "이",
    "가",
    "을",
    "를",
    "에",
    "의",
    "와",
    "과",
    "로",
    "하고",
    # 다음은 연결어미라 의미상 다음 줄로 자연스럽게 이어짐. 사용자 정책상 OK 처리 (제외):
    # "지만", "해서", "인데", "라서", "며", "면서", "다가",
    "거나",
    "처럼",
    "보다",
)

# 연결어미: 줄 끝에 오면 다음 줄로 자연스럽게 이어진다. line_ends_hanging은 통과시킴.
CONNECTIVE_LINE_TAIL_ENDINGS: Tuple[str, ...] = (
    "지만",
    "해서",
    "인데",
    "라서",
    "면서",
    "다가",
    "었고",
    "았고",
    "되어",
    "이며",
    "으면",
    "한 뒤",
    "된 뒤",
    "보니",
    "하니",
)

CONNECTOR_ENDINGS: Tuple[str, ...] = (
    "그런데",
    "하지만",
    "그래서",
    "근데",
    "즉",
    "특히",
    "왜냐하면",
    "이런데",
    "문제는",
    "그리고",
    "그런",
)

COMPLETE_TAIL_SUFFIXES: Tuple[str, ...] = (
    "?",
    "!",
    ".",
    "요",
    "다",
    "죠",
    "세요",
    "까요",
    "나요",
    "습니다",
    "니다",
    "임",
    "함",
    "됨",
    "죠?",
    "나요?",
)

CONCLUSION_MARKERS: Tuple[str, ...] = (
    "결국",
    "핵심",
    "정리",
    "요약",
    "결론",
    "한마디",
    "포인트",
    "즉",
    "그래서",
)

CTA_MARKERS: Tuple[str, ...] = (
    # 명시 CTA
    "댓글",
    "저장",
    "생각",
    "판단",
    "남겨",
    "어떻게",
    "공유",
    "구독",
    # 자연스러운 마무리(미래·관전·통찰·여운) — 정형 CTA 없이도 종료로 인정
    "지켜볼",
    "주목",
    "주목됩",
    "주목할",
    "기대",
    "앞으로",
    "다음",
    "전망",
    "만합니다",
    "될 듯",
    "될 것",
    "이어질",
    "이어집",
    "남아있",
    "지속될",
    "결정될",
    "변할",
    "바뀔",
    "행보",
    "방향",
    "후속",
)

EXPLANATION_PATTERNS: Tuple[str, ...] = (
    "논란이 발생",
    "한계가 존재",
    "현재 이러한",
    "하고 있습니다",
    "되고 있습니다",
    "것으로 보입니다",
    "것으로 알려",
    "에 따르면",
    "관계자에 따르면",
    "보도에 따르면",
    "알아보겠습니다",
    "분석해보면",
    "상황을 설명",
    "라고 합니다",
    "했습니다",
    "이번 사건",
    "발생하고",
    "존재합니다",
    "것입니다",
    "것으로",
)

CONVERSATIONAL_MARKERS: Tuple[str, ...] = (
    "왜",
    "근데",
    "진짜",
    "완전",
    "난리",
    "갈렸",
    "틀립",
    "반전",
    "문제",
    "이상",
    "?",
    "!",
)


INFORMAL_SPEECH_MARKERS: Tuple[str, ...] = (
    "화제야",
    "봤어",
    "할래",
    "해봐",
    "도전해볼래",
    "많아.",
    "있어.",
    "있어?",
    "거야",
    "이야.",
    "이야?",
    "떼창이 래",
    "퍼지고 있어",
    "정말 뜨거워",
    "장면들이 많아",
    "냐면.",
)


def _line_uses_polite_speech(line: str) -> bool:
    text = clean_text(line).rstrip("?!.")
    if not text:
        return True
    polite_tails = ("요", "세요", "습니다", "습니까", "까요", "나요", "드립니다", "주세요", "세요?", "나요?")
    return any(text.endswith(t) for t in polite_tails)


def line_uses_informal_speech(line: str) -> bool:
    text = clean_text(line)
    if not text:
        return False
    if _line_uses_polite_speech(text):
        return False
    if any(marker in text for marker in INFORMAL_SPEECH_MARKERS):
        return True
  # ends with casual speech patterns
    if re.search(r"(?<![요])(?:야|어|지|네|냐|래|봐|해)\??\.?$", text):
        return True
    return False


def script_uses_informal_speech(lines: Sequence[str]) -> bool:
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    return any(line_uses_informal_speech(ln) for ln in cleaned)


def _has_complete_ending(text: str) -> bool:
    return bool(text) and text.endswith(COMPLETE_TAIL_SUFFIXES)


# '-고 있다/습니다' 등 보조동사로 끝나는 완결형 (조사 '고'와 구분)
_COMPLETE_AUXILIARY_TAIL_RE = re.compile(
    r"(?:고\s+(?:있다|있습니다|있어요|됩니다|돼요|합니다|해요|되고\s+(?:있다|있습니다|있어요)))"
    r"|(?:(?:되|하|지|커|늘|줄|받|올|떨|쌓|변|일|발|생|확|증|감|높|낮|커|작|크|많|적|강|약)[고며서]\s+(?:있다|있습니다|있어요|됩니다|돼요))"
    r"\.?$",
    re.IGNORECASE,
)


def _has_complete_auxiliary_verb_phrase(text: str) -> bool:
    return bool(_COMPLETE_AUXILIARY_TAIL_RE.search(clean_text(text)))


def line_is_complete_standalone(line: str) -> bool:
    text = clean_text(line)
    if not text or len(text) < 2:
        return False
    if _has_complete_ending(text):
        return True
    if any(text.endswith(p) for p in PARTICLE_ENDINGS):
        return False
    for conn in CONNECTOR_ENDINGS:
        if text == conn or text.endswith(conn):
            return False
    return len(text) >= 5 and not line_ends_hanging(text)


INCOMPLETE_VERB_FRAGMENTS: Tuple[str, ...] = (
    "갈렸",
    "했",
    "됐",
    "봤",
    "셨",
    "였",
    "렸",
    "쳤",
    "났",
    "해",
    "참",
)

TTS_SPEECH_CONTINUATIONS: Tuple[str, ...] = (
    "보세요",
    "주세요",
    "하세요",
    "나요",
    "까요",
    "드세요",
    "세요",
    "보셨",
    "보시",
    "해보",
)


def line_ends_hanging(line: str) -> bool:
    text = clean_text(line)
    if not text:
        return True
    if _has_complete_ending(text):
        return False
    if _has_complete_auxiliary_verb_phrase(text):
        return False
    # 연결어미 종결 (~었고, ~되어, ~지만, ~인데 등)은 다음 줄과 의미적으로 이어지므로 OK
    # 사용자 정책: "재개되었고," → "SNS에서도..." 같은 흐름 허용
    tail_norm = text.rstrip(",.?! ")
    if any(tail_norm.endswith(c) for c in CONNECTIVE_LINE_TAIL_ENDINGS):
        return False
    for conn in CONNECTOR_ENDINGS:
        if text == conn or text.endswith(conn):
            return True
    if any(text.endswith(p) for p in PARTICLE_ENDINGS):
        return True
    if any(text.endswith(p) for p in INCOMPLETE_VERB_FRAGMENTS):
        return True
    if re.search(r"(은|는|이|가|을|를|에|의|와|과|로)$", text):
        return True
    if len(text) <= 12 and not _has_complete_ending(text):
        return True
    return False


def line_needs_merge_with_next(line: str) -> bool:
    """다음 줄과 합쳐야 하는 미완성 줄( hang + 연결 어미 )."""
    text = clean_text(line)
    if not text:
        return False
    if _has_complete_ending(text) or _has_complete_auxiliary_verb_phrase(text):
        return False
    if line_ends_hanging(text):
        return True
    if text.endswith(("고", "며", "서", "는", "을", "를", "가", "이", "의", "에", "와", "과", "로")):
        return True
    return False


def merge_tts_speech_fragments(lines: Sequence[str]) -> List[str]:
    """TTS가 끊기는 '동참해' + '보세요!' 같은 분절을 한 줄로 병합."""
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if not cleaned:
        return []
    merged: List[str] = []
    idx = 0
    while idx < len(cleaned):
        cur = cleaned[idx]
        while idx + 1 < len(cleaned):
            nxt = cleaned[idx + 1].lstrip()
            should_merge = False
            if line_needs_merge_with_next(cur):
                should_merge = True
            elif cur.rstrip("!?., ").endswith(("해", "하", "참")) and any(
                nxt.startswith(p) for p in TTS_SPEECH_CONTINUATIONS
            ):
                should_merge = True
            elif cur.endswith((" ", "에", "도", "만")) and len(cur) <= 14 and any(
                nxt.startswith(p) for p in TTS_SPEECH_CONTINUATIONS
            ):
                should_merge = True
            if not should_merge:
                break
            idx += 1
            joiner = "" if cur.endswith((" ", "에", "도")) or nxt.startswith(("보", "주", "하", "세")) else " "
            cur = clean_text(f"{cur.rstrip()}{joiner}{nxt}")
        merged.append(cur)
        idx += 1
    return merged


def merge_hanging_line_pairs(lines: Sequence[str]) -> List[str]:
    """조사/접속사로 끊긴 인접 줄을 TTS·자막용 완결 문장으로 병합."""
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if not cleaned:
        return []
    merged: List[str] = []
    idx = 0
    while idx < len(cleaned):
        cur = cleaned[idx]
        while idx + 1 < len(cleaned) and line_needs_merge_with_next(cur):
            idx += 1
            cur = clean_text(f"{cur} {cleaned[idx]}")
        merged.append(cur)
        idx += 1
    return merged


def _normalize_phrase(text: str) -> str:
    return re.sub(r"\s+", " ", clean_text(text).lower()).strip()


def dedupe_adjacent_and_tail_phrases(lines: Sequence[str]) -> List[str]:
    """인접·꼬리 구간 중복 문장(예: ending 반복) 제거."""
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if not cleaned:
        return []
    out: List[str] = []
    for ln in cleaned:
        norm = _normalize_phrase(ln)
        if out and _normalize_phrase(out[-1]) == norm:
            continue
        out.append(ln)
    for i in range(len(out) - 1, 0, -1):
        norm_i = _normalize_phrase(out[i])
        if not norm_i:
            continue
        for j in range(i - 1, max(-1, i - 6), -1):
            if _normalize_phrase(out[j]) == norm_i:
                out.pop(j)
                i -= 1
                break
    return out


def tail_has_duplicate_phrases(lines: Sequence[str]) -> bool:
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if len(cleaned) < 2:
        return False
    tail = cleaned[-6:]
    norms = [_normalize_phrase(x) for x in tail if _normalize_phrase(x)]
    return len(norms) != len(set(norms))


def pair_completes_flow(line_a: str, line_b: str) -> bool:
    if not line_ends_hanging(line_a):
        return True
    return line_is_complete_standalone(line_b) and not line_ends_hanging(line_b)


def _line_has_markers(line: str, markers: Sequence[str]) -> bool:
    text = clean_text(line)
    return bool(text) and any(m in text for m in markers)


def _line_is_ending_conclusion(line: str) -> bool:
    text = clean_text(line)
    if not text:
        return False
    if re.search(r"(번째 줄|줄입니다\.?$)", text):
        return False
    if _line_has_markers(text, CONCLUSION_MARKERS):
        return True
    return _line_is_decisive_conclusion(text)


def _ending_zone_lines(lines: Sequence[str], zone: int = 3) -> List[str]:
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if not cleaned:
        return []
    return cleaned[-zone:]


def _line_is_decisive_conclusion(line: str) -> bool:
    """키워드 마커 없이도 단정형 존댓말 결론인지 판별."""
    text = clean_text(line)
    if not text or line_ends_hanging(text):
        return False
    if any(p in text for p in EXPLANATION_PATTERNS):
        return False
    if _line_has_markers(text, CTA_MARKERS):
        return False
    if _line_has_markers(text, CONCLUSION_MARKERS):
        return True
    if not (_has_complete_ending(text) or _has_complete_auxiliary_verb_phrase(text)):
        return False
    if _line_uses_polite_speech(text):
        return len(text) >= 8
    bare = text.rstrip(".!?")
    if len(bare) >= 10 and bare.endswith(("다", "임", "함")):
        return True
    return False


def _tail_explanation_ratio(lines: Sequence[str], tail_n: int = 3) -> float:
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if not cleaned:
        return 0.0
    tail = cleaned[-tail_n:]
    hits = sum(1 for ln in tail if any(p in ln for p in EXPLANATION_PATTERNS))
    return hits / len(tail)


def analyze_sentence_flow(lines: Sequence[str]) -> Dict[str, Any]:
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    incomplete_indices: List[int] = []
    incomplete_lines: List[str] = []
    reasons: Dict[int, str] = {}

    for i, line in enumerate(cleaned):
        if not line_ends_hanging(line):
            continue
        if i + 1 >= len(cleaned):
            incomplete_indices.append(i)
            incomplete_lines.append(line)
            reasons[i] = "hangs_without_next_line"
            continue
        if not pair_completes_flow(line, cleaned[i + 1]):
            incomplete_indices.append(i)
            incomplete_lines.append(line)
            reasons[i] = "next_line_does_not_complete_flow"

    if len(cleaned) >= 3:
        ending_zone = _ending_zone_lines(cleaned, zone=3)
        ending_structure_issues: List[str] = []
        pre_cta = ending_zone[:-1] if len(ending_zone) > 1 else []
        if pre_cta and not any(_line_is_ending_conclusion(ln) for ln in pre_cta):
            if _line_has_markers(ending_zone[-1], CTA_MARKERS):
                ending_structure_issues.append(pre_cta[-1])

        return {
            "script_sentence_incomplete_count": len(incomplete_indices),
            "script_sentence_incomplete_lines": incomplete_lines[:20],
            "incomplete_indices": incomplete_indices,
            "incomplete_reasons": reasons,
            "script_ending_structure_issue_count": len(ending_structure_issues),
            "script_ending_structure_issues": ending_structure_issues[:10],
        }

    return {
        "script_sentence_incomplete_count": len(incomplete_indices),
        "script_sentence_incomplete_lines": incomplete_lines[:20],
        "incomplete_indices": incomplete_indices,
        "incomplete_reasons": reasons,
        "script_ending_structure_issue_count": 0,
        "script_ending_structure_issues": [],
    }


def compute_explanation_style_ratio(lines: Sequence[str]) -> float:
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if not cleaned:
        return 0.0
    hits = sum(1 for ln in cleaned if any(p in ln for p in EXPLANATION_PATTERNS))
    return round(hits / len(cleaned), 3)


def compute_conversational_style_score(lines: Sequence[str]) -> int:
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if not cleaned:
        return 0
    expl_ratio = compute_explanation_style_ratio(cleaned)
    conv_hits = sum(
        1 for ln in cleaned if any(m in ln for m in CONVERSATIONAL_MARKERS) or ln.endswith("?")
    )
    complete_ratio = sum(1 for ln in cleaned if line_is_complete_standalone(ln)) / len(cleaned)
    score = int(round(100 - expl_ratio * 70 + (conv_hits / len(cleaned)) * 25 + complete_ratio * 15))
    return max(0, min(100, score))


def has_clear_conclusion(lines: Sequence[str]) -> bool:
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if len(cleaned) < 3:
        return False
    ending_zone = _ending_zone_lines(cleaned, zone=3)
    pre_cta = ending_zone[:-1] if len(ending_zone) > 1 else []
    has_conclusion = any(_line_is_ending_conclusion(ln) for ln in pre_cta)
    has_cta = any(_line_has_markers(ln, CTA_MARKERS) for ln in ending_zone[-2:])
    no_hanging_tail = not line_ends_hanging(cleaned[-1]) and not line_ends_hanging(cleaned[-2])
    return bool(has_conclusion and has_cta and no_hanging_tail)


def ending_needs_regeneration(lines: Sequence[str], flow: Dict[str, Any]) -> bool:
    cleaned = [clean_text(str(x)) for x in lines if clean_text(str(x))]
    if not cleaned:
        return True
    tail_indices = set(range(max(0, len(cleaned) - 6), len(cleaned)))
    tail_incomplete = any(i in tail_indices for i in flow.get("incomplete_indices") or [])
    if tail_incomplete:
        return True
    if not has_clear_conclusion(cleaned):
        return True
    if _tail_explanation_ratio(cleaned, tail_n=3) >= 0.67:
        return True
    if line_ends_hanging(cleaned[-1]):
        return True
    if tail_has_duplicate_phrases(cleaned):
        return True
    return False


def _build_ending_regeneration_prompt(body_lines: List[str], context: Dict[str, Any]) -> str:
    topic = str(context.get("topic") or context.get("selected_topic", {}).get("topic") or "")
    issue = context.get("issue_details") or {}
    article_source = context.get("article_source") or {}
    takeaway = str(
        context.get("takeaway")
        or issue.get("takeaway_message")
        or context.get("satisfying_takeaway")
        or ""
    )
    facts = issue.get("facts") or article_source.get("facts") or []
    articles = article_source.get("articles") or []
    return f"""
너는 쇼츠 대본 ending 전문가다.
아래 앞부분 대본은 절대 수정하지 말고, 마지막 3~5줄(ending)만 새로 작성하라.

[앞부분 대본 — 수정 금지]
{json.dumps(body_lines, ensure_ascii=False, indent=2)}

[토픽] {topic}
[핵심 takeaway] {takeaway}
[확인된 facts] {json.dumps(facts[:8], ensure_ascii=False)}
[기사 발췌] {json.dumps(articles[:2], ensure_ascii=False)[:6000]}

필수 ending 구조 (4줄):
1) **결론** — "결국" 또는 "핵심"으로 시작하는 핵심 결론 (기사 fact 기반, **격식체(합니다체)** 단정형)
2) **강조** — 핵심 메시지 재강조 (왜 중요한지)
3) **의미** — 시청자에게 남는 한 줄 (이 사건이 시청자에게 어떤 의미인지)
4) **자연스러운 마무리** — 미래 전망, 관전 포인트, 통찰, 여운 중 하나로 끝낸다 (**격식체 ~합니다/~겠습니다/~만합니다/~될 듯합니다**)

절대 금지:
- 조사/접속사로 끝나는 줄, 설명문/뉴스체, 번호/괄호/이모지
- 기사에 없는 사실·범용 템플릿·**반말**
- **해요체 종결** (~해요/~었어요/~예요/~네요/~보세요/~마세요/~세요/~죠 등) — 격식체로만 종결
- **명사·감탄사 단편 종결** (~선언, ~논란, ~함, ~중 등) — 반드시 동사로 마무리
- **정형 CTA 강제 금지**: "여러분은 어떻게 생각하십니까?", "댓글로 알려주세요", "어떻게 보시나요?", "여러분 의견은?" 같은 형식화된 CTA는 쓰지 말 것. 미래 전망·관전 포인트·여운으로 자연스럽게 마무리한다 (예: "앞으로는 어떤 변화가 이어질지 지켜볼 만합니다", "다음 행보가 주목됩니다", "결국 관건은 다음 단계의 결정에 달려있습니다")

규칙:
- 각 줄 72자 이하 권장, **한 문장=한 줄**, **격식체(합니다체)** 통일

JSON만 출력:
{{
  "ending_lines": ["결론 줄", "강조 줄", "의미 줄(시청자에게 남는 의미)", "마무리 줄(미래 전망·관전 포인트·여운)"],
  "conclusion": "한 줄 요약",
  "cta": "마무리 한 줄 (자연스러운 미래 시제 또는 관전 포인트, 정형 CTA 강제 X)"
}}
"""


def _trim_script_line(text: str, max_len: int = 72) -> str:
    line = clean_text(text)
    if len(line) <= max_len:
        return line
    cut = line[: max_len - 1].rstrip()
    if cut.endswith(("은", "는", "이", "가", "을", "를", "에", "의", "와", "과", "로", "고")):
        cut = cut[:-1].rstrip()
    return cut + "…"


def build_article_fallback_ending(context: Dict[str, Any]) -> List[str]:
    """GPT ending 실패 시 기사 takeaway/facts 기반 ending 3줄 조립."""
    issue = context.get("issue_details") or {}
    article_source = context.get("article_source") or {}
    takeaway = clean_text(
        str(
            context.get("takeaway")
            or issue.get("takeaway_message")
            or context.get("satisfying_takeaway")
            or ""
        )
    )
    facts = issue.get("facts") or article_source.get("facts") or []
    fact_text = clean_text(str(facts[0])) if facts else ""

    if takeaway and not takeaway.startswith(("결국", "핵심")):
        conclusion = _trim_script_line(f"결국 핵심은 {takeaway.rstrip('.')}입니다")
    elif takeaway:
        conclusion = _trim_script_line(takeaway)
    elif fact_text:
        conclusion = _trim_script_line(f"핵심은 {fact_text.rstrip('.')}입니다")
    else:
        topic = clean_text(str(context.get("topic") or context.get("selected_topic", {}).get("topic") or "이 이슈"))
        conclusion = _trim_script_line(f"결국 {topic}의 핵심을 짚어봤습니다")

    if fact_text and _normalize_phrase(fact_text) != _normalize_phrase(conclusion):
        emphasize = _trim_script_line(fact_text if fact_text.endswith((".", "!", "?", "요", "다")) else f"{fact_text}입니다")
    elif takeaway:
        emphasize = _trim_script_line(f"이 부분이 {takeaway.rstrip('.')}의 핵심입니다")
    else:
        emphasize = _trim_script_line("앞으로 변화를 지켜봐야 합니다")

    if _normalize_phrase(emphasize) == _normalize_phrase(conclusion):
        emphasize = _trim_script_line("이게 바로 논점입니다")

    cta = _trim_script_line("여러분은 어떻게 보시나요? 댓글로 의견 남겨주세요")
    lines = [conclusion, emphasize, cta]
    return [ln for ln in lines if ln and not line_ends_hanging(ln)]


def _apply_ending_to_body(body: List[str], ending_lines: List[str]) -> List[str]:
    if len(body) < 5:
        return body + ending_lines
    replace_n = min(5, max(3, len(body) // 4))
    if len(body) - replace_n < 5:
        replace_n = 3
    return body[: len(body) - replace_n] + ending_lines


def _validate_ending_lines(body: List[str], ending_lines: List[str]) -> bool:
    if len(ending_lines) < 3 or len(ending_lines) > 6:
        return False
    if any(len(ln) > 72 for ln in ending_lines):
        return False
    if any(line_ends_hanging(ln) for ln in ending_lines):
        return False
    return has_clear_conclusion(body + ending_lines)


def regenerate_script_ending(
    lines: List[str],
    context: Dict[str, Any],
    ask_json_fn: Optional[AskJsonFn],
) -> Tuple[List[str], bool, str]:
    if len(lines) < 6:
        return lines, False, ""

    replace_n = min(5, max(3, len(lines) // 4))
    body = lines[:-replace_n]
    if len(body) < 5:
        body = lines[:-3]
        replace_n = 3
    if len(body) < 5:
        return lines, False, ""

    if ask_json_fn:
        prompt = _build_ending_regeneration_prompt(body, context)
        takeaway = clean_text(
            str(
                context.get("takeaway")
                or (context.get("issue_details") or {}).get("takeaway_message")
                or context.get("satisfying_takeaway")
                or "이 이슈의 핵심입니다"
            )
        )[:18]
        fallback = {
            "ending_lines": [
                takeaway or "핵심은 여기입니다",
                "이게 포인트입니다",
                "어떻게 보셨나요?",
            ],
            "conclusion": takeaway,
            "cta": "어떻게 보셨나요?",
        }
        # Patch #62: ending 재작성 default OFF (영상 1편당 GPT 호출 ↓)
        # ENABLE_ENDING_REWRITE=true 면 켜기
        import os as _os
        if _os.getenv("ENABLE_ENDING_REWRITE", "false").strip().lower() in ("1", "true", "yes", "y"):
            try:
                result = ask_json_fn(
                    "쇼츠 ending 재작성",
                    prompt,
                    model="gpt-5-mini",  # Patch #62: gpt-5.5 → gpt-5-mini (단순 작업)
                    fallback=fallback,
                )
                raw_ending = result.get("ending_lines") or []
                if isinstance(raw_ending, list):
                    ending_lines = [clean_text(str(x)) for x in raw_ending if clean_text(str(x))]
                    if _validate_ending_lines(body, ending_lines):
                        return body + ending_lines, True, "gpt"
            except Exception:
                pass

    article_ending = build_article_fallback_ending(context)
    if _validate_ending_lines(body, article_ending):
        return _apply_ending_to_body(lines, article_ending), True, "article_fallback"

    return lines, False, ""


def finalize_shorts_script(
    data: Dict[str, Any],
    *,
    context: Optional[Dict[str, Any]] = None,
    ask_json_fn: Optional[AskJsonFn] = None,
) -> Dict[str, Any]:
    """문장 흐름 검사 + ending GPT 재생성. fallback CTA 주입은 하지 않음."""
    ctx = dict(context or {})
    lines = [clean_text(str(x)) for x in (data.get("script_lines") or []) if clean_text(str(x))]
    lines = merge_hanging_line_pairs(lines)
    lines = merge_tts_speech_fragments(lines)
    lines = dedupe_adjacent_and_tail_phrases(lines)
    warnings: List[str] = []

    flow = analyze_sentence_flow(lines)
    expl_ratio = compute_explanation_style_ratio(lines)
    conv_score = compute_conversational_style_score(lines)
    ending_regenerated = False

    if ending_needs_regeneration(lines, flow):
        new_lines, ok, ending_method = regenerate_script_ending(lines, ctx, ask_json_fn)
        if ok:
            lines = new_lines
            ending_regenerated = True
            if ending_method == "article_fallback":
                warnings.append("ending_applied_article_fallback")
            else:
                warnings.append("ending_regenerated_via_gpt")
            flow = analyze_sentence_flow(lines)
            expl_ratio = compute_explanation_style_ratio(lines)
            conv_score = compute_conversational_style_score(lines)
        else:
            replace_n = min(5, max(3, len(lines) // 4))
            body = lines[:-replace_n] if len(lines) - replace_n >= 5 else lines[:-3]
            article_ending = build_article_fallback_ending(ctx)
            if len(body) >= 5 and _validate_ending_lines(body, article_ending):
                lines = body + article_ending
                ending_regenerated = True
                warnings.append("ending_applied_article_fallback")
                flow = analyze_sentence_flow(lines)
                expl_ratio = compute_explanation_style_ratio(lines)
                conv_score = compute_conversational_style_score(lines)
            else:
                warnings.append("ending_regeneration_failed")

    clear_conclusion = has_clear_conclusion(lines)
    grammar_incomplete = int(flow.get("script_sentence_incomplete_count") or 0)
    structure_issues = int(flow.get("script_ending_structure_issue_count") or 0)
    clear_ending = clear_conclusion and grammar_incomplete == 0

    data["script_lines"] = lines
    data["final_lines"] = lines[-3:] if lines else []
    data["full_text"] = " ".join(lines)
    data["script_has_clear_ending"] = clear_ending
    data["script_has_clear_conclusion"] = clear_conclusion
    data["script_sentence_incomplete_count"] = grammar_incomplete
    data["script_sentence_incomplete_lines"] = list(flow.get("script_sentence_incomplete_lines") or [])
    data["script_ending_structure_issue_count"] = structure_issues
    data["script_ending_structure_issues"] = list(flow.get("script_ending_structure_issues") or [])
    data["ending_regenerated"] = ending_regenerated
    data["explanation_style_ratio"] = expl_ratio
    data["conversational_style_score"] = conv_score
    data["script_ending_warning"] = "; ".join(warnings) if warnings else ""
    if lines and clear_conclusion:
        data["cta"] = str(data.get("cta") or lines[-1])
    return data


# Backward-compatible aliases used in tests / imports
def validate_and_fix_script_ending(
    data: Dict[str, Any],
    *,
    context: Optional[Dict[str, Any]] = None,
    ask_json_fn: Optional[AskJsonFn] = None,
) -> Dict[str, Any]:
    return finalize_shorts_script(data, context=context, ask_json_fn=ask_json_fn)


def is_incomplete_script_line(line: str) -> bool:
    return line_ends_hanging(line)


_is_incomplete_script_line = is_incomplete_script_line
