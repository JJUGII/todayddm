# TODO（우선순위 작업 큐）

> AI·개발자가 다음에 무엇을 할지 정하는 **지시 큐**. 완료 항목은 **완료** 섹션으로 옮기고, 새 이슈는 `[HIGH]` 등으로 추가한다.  
> 코드 전역 `TODO:` 주석은 별도 스캔되지 않았을 수 있음.

---

## 완료（참고）

- **2026-05-13**: `validate_rendered_mp4` ffprobe·디코드 스모크 기반 완화; 렌더 실패 시에도 `quality_report_{stamp}.json` 이중 저장; yt-dlp H.264 우선 포맷; 줄 단위 씬 최소 길이·짧은 컷 연속 완화; Telegram 실패 로그 grep 확장.
- **2026-05-13**: 장시간 파이프라인 가시성 — `pipeline_progress` + subprocess 태그 로그 + scene planner / scene detect / quality_report / night-render-test 연동.
- **2026-05-13**: `broll-retag` 2회차 증분 스킵 경로 키 정합（`todayddm_broll_retag.py`: `_resolve_index_media_path`, stock 기준 상대 키, raw pass-through 제외）.

---

## HIGH

1. **`todayddm_trend_factory.py` 분할 검토**  
   - 원인: 단일 파일 과대로 유지보수·테스트·머지 비용 큼.  
   - 방향: 렌더 / 트렌드 수집 / GPT 호출 / YouTube 다운로드 등 **논리 단위**로 모듈 분리（기존 public API·CLI 동작 유지）.

2. **ffmpeg/ffprobe 호출 패턴 정리（중앙 모듈화 후보）**  
   - 현황: `extract_scene_clip` 등에서 CLI 인자 하드코딩, MoviePy `ffmpeg_params` 별도.  
   - 방향: 공통 래퍼（타임아웃·로그·에러 문자열）로 모으기 — **RULES.md**와 정합.

3. **Telegram `TODAYDDM_DIR`·경로 설정의 환경 변수화**  
   - 현황: 봇 코드에 `~/openclaw_automations/todayddm` 상수.  
   - 방향: `.env`로 오버라이드 가능하게（기본값 유지）.

4. **작업 완료 후 문서 갱신 루틴 내재화**  
   - `CURRENT_STATUS.md` / `TODO.md` / `KNOWN_ISSUES.md`를 PR 템플릿 또는 체크리스트에 포함（`AI_CONTEXT/README.md` 규칙 따름）.

5. **조회수형 Shorts 구조 고도화 2차**  
   - 현황: `hook/beats/ending/cta`, `scene_plan`, `tts_emotion_map`, 확장 quality_report 1차 반영됨.  
   - 후속: beat별 semantic asset relevance 가중치 튜닝, 중반 pacing 자동 보정, CTA 논쟁성 스코어러 추가.

6. **Telegram 운영 관제 명령 회귀 테스트 자동화**  
   - 현황: 자연어/콜백 분기 대폭 증가.  
   - 후속: 핵심 라우팅에 대한 스모크 시나리오 스크립트 추가.

---

## MEDIUM

1. **`grep`/정적 분석으로 `TODO`·`FIXME` 주석 정리**  
   - 저장소 전체 검색 후 본 파일과 `KNOWN_ISSUES.md`에 반영.

2. **통합 스모크 스크립트**  
   - `python -m py_compile` + `--mode job-queue` +（데이터 있을 때）`candidates` 등 최소 검증.

3. **`run_stock_placeholder` 등 플레이스홀더 API**  
   - 실제 데이터 소스 연동 또는 명시적 "미구현" 응답으로 사용자 혼동 방지（봇 코드 확인）.

4. **OpenCV 선택 경로**  
   - `analyze_scene_clip_basic`는 OpenCV 없어도 동작하나, 품질 이점 문서화.

---

## LOW

1. **`.env.example` 정리**  
   - 봇 파일 상단 주석 + `todayddm_trend_factory` 환경 변수를 한 파일로（비밀 값 없이）.

2. **`template_assets/`·`jobs/` 목록을 PROJECT_CONTEXT에 반영**  
   - 실제 디렉터리 스캔 후 트리 보강.

3. **성능 프로파일링**  
   - MoviePy 렌더 구간 병목 측정（운영 환경별）.

4. **문서 한영 병기**  
   - 외부 협업 시 영어 섹션 추가 검토.

5. **short_warning 운영 임계치 검증**  
   - 현황: quality checker는 25~58초 허용, 25초 미만 warning.  
   - 후속: 실제 업로드 성과 기반으로 권장 구간(35~50초) 가중치 재보정.

6. **morning-render-report CLI 모드 구현 검토**  
   - 현황: Telegram은 모드 존재 시 우선 사용, 없으면 로그/리포트 fallback.  
   - 후속: `todayddm_cli.py --mode morning-render-report` 정식 모드 추가 여부 결정.

---

## 제외（코드에 없으면 여기 넣지 말 것）

- Gemini API 통합  
- 신규 웹 대시보드  
→ **아이디어**로만 별도 기획 문서에 기록.
