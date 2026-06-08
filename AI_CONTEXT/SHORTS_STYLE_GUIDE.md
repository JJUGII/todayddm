# SHORTS_STYLE_GUIDE.md

> 본 가이드는 **디자인 문서가 아니라** `todayddm_trend_factory.py`（프롬프트）, `hook_scoring.py`, `pd_reviewer.py` 등 **코드에 이미 반영된 규칙**을 정리한 것이다.  
> 코드에 없는 연출 규칙은 **「아이디어」** 절에만 둔다.

---

## 1. 채널·포지셔닝（환경 변수 + 프롬프트）

- 기본 채널 표기: `CHANNEL_NAME`, `CHANNEL_HANDLE`（`todayddm_trend_factory.py`）.
- `recommend_hot_topics` 시스템 프롬프트: **"뉴스 요약이 아니라 지금 사람들이 실제로 끝까지 보는 쇼츠 소재"**를 명시.
- **"지금 뭐 뜸?" 스타일**: 브랜드 문구를 코드에 고정 문자열로 두지는 않았으나, 위 프롬프트의 **수익화형 쇼츠 편집장** 롤과 합치면 **실시간 이슈·반응** 톤이 목표임.

---

## 2. 첫 2~3초 후킹（`hook_scoring.py`）

- 함수: `score_first_3_seconds(script_lines, ctr_pack, visual_assets=…)`.
- **첫 줄 길이**: 대략 8~52자 권장（너무 짧거나 길면 경고）.
- **훅 단어**: `충격`, `반전`, `실화`, `최초`, `긴급`, `왜`, `뭐` 등 리스트 `_HOOK_WORDS` + 물음표.
- **제목 정합**: 첫 줄과 제목 키워드 겹침 권장.
- **설명·인사 톤 패널티**: `_EXPLAIN_START` 정규식（`오늘은`, `안녕하세요`, `정리해` 등）에 매치되면 **훅 약화**로 감점.
- **리텐션 큐**: `끝까지`, `반전`, `댓글` 등이 첫 줄에 없으면 추가 경고 가능.

→ **뉴스 앵커 톤（차분한 설명 시작）은 점수상 불리**하도록 설계됨.

---

## 3. PD 검수（`pd_reviewer.py`） — Patch #81-A 데이터 기반 점수표

> **2026-06-07 리팩토링**: deep-research(105 agents) 검증 결과를 반영해 자체 추정 휴리스틱을 데이터 기반 항목으로 재설계.

### 검증된 사실 (high confidence)
1. **첫 2~3초 = swipe 결정 구간**, 이탈 50~60% 발생 — YouTube Korea 공식, Esquire Korea, Opus.pro 3.3B 분석
2. **hook-early + climax-last** = 한국 정보 쇼츠 캐논 — Esquire Korea (창작자 "오!모"), Brunch
3. YouTube 알고리즘이 **AVD + APV 둘 다 공식 랭킹 시그널** — support.google.com/youtube/answer/11914225
4. retention **70%+ healthy, <50% 구조적 문제** — humbleandbrag, Socialinsider 2025
5. retention 벤치마크는 **비슷한 길이끼리 상대 비교** (고정 % 아님) — YT 분석도구 내장

### 새 점수표 (시작 70, 통과 50)
| 항목 | 감점 | 측정 |
|---|---|---|
| HOOK_STRENGTH | -25 ~ 0 | 첫 문장 질문/숫자/놀라움/단정 신호 부재 |
| CLIMAX_LAST | -15 ~ 0 | 마지막 1~2문장 reveal/관전 포인트 부재 |
| TITLE_HOOK_OVERLAP | -10 ~ 0 | 제목 키워드가 첫 문장에 없음 |
| TOPIC_DENSITY | -10 ~ 0 | must_keywords 본문 등장 2개 미만 |
| LENGTH_FIT | -10 ~ 0 | 첫 문장 60자 초과 |
| 뉴스체 | -6 | (기존 -14에서 약화 — 정보 쇼츠는 약간 OK) |
| 메타 발화 FATAL | -25 + skip | "기사 본문을 보내", "제공된 자료" 등 |
| 토픽 부정 FATAL | -25 + skip | "확인되지 않습니다" 등 |
| 메타 누출 FATAL | -25 + skip | "나무위키", "CC BY-NC-SA", "reCAPTCHA" 등 |
| risk_level high FATAL | -25 + skip | |
| copyright high FATAL | -20 + skip | |

### 삭제된 항목 (외부 근거 없음 + 시스템 정책 불일치)
- ~~asset_ready_score -18 ~ -8~~ — broll 차단 정책상 자료 부족이 정상
- ~~comment_trigger -6~~ — simple 모드에서 토픽에 없음
- ~~retention_device -5~~ — 위와 동일
- ~~첫 문장 < 8자 -12 (길이 기반)~~ → hook 강도 기반 -25로 재해석

### 검증 결과 (실제 영상으로 정량 검증)
- 오동지 (실제 폐기 영상): **35점 + skip** + "나무위키 메타 노출" FATAL ✅
- 금리 인하 (이상적 대본): **60점 + make** ✅

### 탈락 (refuted ≥2-vote in deep-research)
✗ "3~5초 정확한 hook 구간" / ✗ "15s = 3 hook + 10 body + 2 CTA" / ✗ "훅은 질문/충격이어야" / ✗ "0.5초 안에 이해돼야"

---

## 4. 조회수형·플랫폼 신호（`recommend_hot_topics` JSON 스키마）

프롬프트가 요구하는 후보 필드（일부）:

- `why_hot`, `freshness_reason`, `platform_signal`（YouTube/Shorts/릴스/틱톡/댓글/조회수 등）.
- `youtube_view_score`, `youtube_comment_score`, `youtube_recency_score`, `youtube_velocity_score` 등 **YouTube 지표 필드**.
- `viewer_click_reason`, `retention_device`, `comment_trigger` — **클릭·유지·댓글 유도**.
- `content_type`: `반응형/논란형/반전형/…` 열거（기본값 처리 `t.setdefault("content_type", "반응형")` 존재）.

→ **"조회수형"은 코드 상 명칭이 아니라 프롬프트·스키마가 지향하는 방향**으로 이해한다.

---

## 5. 자막·가독성（코드 기반）

- `SUBTITLE_PLACEMENT`, `SUBTITLE_BACKGROUND_COLOR` 등 환경 변수（`todayddm_trend_factory.py`）.
- PD 검수에서 첫 자막 **10~40자 내외** 권장 메시지 존재.

---

## 6. 화면 움직임·템포

- `analyze_scene_clip_basic`: 밝기·모션 `fast/medium/slow` 휴리스틱（OpenCV 사용 가능 시）.
- MoviePy 합성으로 레이어·전환 구성（세부 연출 규칙은 **씬 빌더 함수별로 코드 확인 필요**）.

---

## 7. CTA·수익

- `monetization` dict, `revenue_plan` CLI, 프롬프트 내 수익화형 언급.
- 구체 CTA 문구 템플릿은 **패키징·모네타이제이션 모듈**에서 확인（본 문서에 전부 복사하지 않음）.

---

## 8. 중국·해외 반응형 콘텐츠

- **코드상 명시된 전용 규칙 없음**（`중국` 키워드 grep 미매칭）.
- 검색 시드 예시에 **한국 반응**, **틱톡/릴스** 등 표현은 존재（`collect_today_trends` 인근 문자열）.
- **아이디어**: 해외 반응 클립을 안전 각도（`safe_angle`）로 다루는 후보 필드는 프롬프트에 이미 `safe_angle`, `must_avoid` 등이 있음 — **지역 특화 문구 추가는 프롬프트 수정으로 검토**.

---

## 9. 반복 장면 최소화

- 명시적 규칙 문장은 **SHORTS_STYLE_GUIDE 전용으로 추출된 코드 없음**.
- B-roll 선택·씬 플랜（`todayddm_scene_analyzer.py`, `todayddm_broll_selector.py`）에서 중복 완화 로직이 있을 수 있음 → **확인 필요**.

---

## 10. 요약 체크리스트（편집 시）

1. 첫 줄이 **짧은 질문·단정·숫자**인가?（`hook_scoring`）  
2. 제목 핵심 단어가 첫 줄에 **반복**되는가?  
3. **인사·설명 시작**이 아닌가?（`_EXPLAIN_START`）  
4. **플랫폼 신호·최신성** 필드가 채워졌는가?（GPT 후보 JSON）  
5. `risk_level`, `must_avoid`가 과도한 단정을 막는가?

---

*스타일 변경 시 반드시 `hook_scoring.py` / `pd_reviewer.py` / `recommend_hot_topics` 프롬프트를 함께 리뷰한다.*
