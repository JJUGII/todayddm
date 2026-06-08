from __future__ import annotations

from typing import Any, Dict, List

try:
    from pipeline_progress import pline, set_pipeline_stage
except ImportError:  # pragma: no cover

    def pline(tag: str, msg: str) -> None:
        print(f"[{tag}] {msg}", flush=True)

    def set_pipeline_stage(stage: str, detail: str = "") -> None:
        print(f"[pipeline] stage={stage} {detail}".strip(), flush=True)


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").strip().split())


def build_scene_plan(
    script_data: Dict[str, Any],
    issue_details: Dict[str, Any],
    selected_topic: Dict[str, Any],
) -> Dict[str, Any]:
    """
    대본 beat 목적 기반 scene plan 생성.
    렌더 파이프라인 내부에서 참고하는 lightweight planner.
    """
    hook = _clean_text(script_data.get("hook"))
    beats = [str(x).strip() for x in (script_data.get("beats") or []) if str(x).strip()]
    ending = _clean_text(script_data.get("ending"))
    cta = _clean_text(script_data.get("cta") or selected_topic.get("comment_trigger") or "여러분은 어떻게 생각하시나요?")
    if not beats:
        beats = [str(x).strip() for x in (script_data.get("script_lines") or []) if str(x).strip()]

    base_places = [str(x).strip() for x in (selected_topic.get("real_scene_search_queries") or []) if str(x).strip()]
    visual_keywords = [str(x).strip() for x in (issue_details.get("visual_keywords") or []) if str(x).strip()]
    scene_rows: List[Dict[str, Any]] = []
    set_pipeline_stage("scene_plan", "build_scene_plan")
    total_steps = 1 + len(beats) + 2  # hook + beats + ending + cta
    step_i = 0

    def _append_row(text: str, purpose: str, idx: int) -> None:
        t = _clean_text(text)
        if not t:
            return
        tags: List[str] = []
        low = t.lower()
        if any(k in low for k in ("충격", "반전", "놀라", "긴장", "문제", "논란")):
            tags.extend(["reaction", "tension"])
        if any(k in low for k in ("회사", "사무", "회의", "직원", "출근")):
            tags.extend(["office", "workplace"])
        if any(k in low for k in ("댓글", "반응", "커뮤니티", "sns")):
            tags.extend(["phone_sns", "comments"])
        if not tags:
            tags.append("story")
        scene_rows.append(
            {
                "scene_index": len(scene_rows),
                "beat_index": idx,
                "purpose": purpose,
                "line": t,
                "required_visual_tags": tags[:4],
                "search_queries": (base_places + visual_keywords + tags)[:8],
            }
        )

    step_i += 1
    pline("scene-plan", f"{step_i}/{total_steps} processing hook line={hook[:72]!r}")
    _append_row(hook, "hook", 0)
    for i, beat in enumerate(beats, 1):
        step_i += 1
        snippet = beat[:72] + ("…" if len(beat) > 72 else "")
        pline("scene-plan", f"{step_i}/{total_steps} processing beat {i}/{len(beats)} line={snippet!r}")
        _append_row(beat, "beat", i)
    step_i += 1
    pline("scene-plan", f"{step_i}/{total_steps} processing ending line={ending[:72]!r}")
    _append_row(ending, "ending", len(beats) + 1)
    step_i += 1
    pline("scene-plan", f"{step_i}/{total_steps} processing cta line={cta[:72]!r}")
    _append_row(cta, "cta", len(beats) + 2)

    return {
        "hook": hook,
        "beats": beats,
        "ending": ending,
        "cta": cta,
        "scene_plan": scene_rows,
        "scene_count": len(scene_rows),
    }
