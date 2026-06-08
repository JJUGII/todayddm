# Project Context（프로젝트 맥락）

> **역할**: 설계 철학 + 전체 구조. 새 채팅에서 프로젝트를 이해하는 **1순위 문서**.  
> **근거**: `todayddm_cli.py`, `todayddm_trend_factory.py`, `job_queue.py`, `common.py`, `hook_scoring.py`, `pd_reviewer.py`, `todayddm_stock/collect_broll.py`, `README.md`, 상위 `openclaw_telegram_bot/telegram_openclaw_bot.py`.  
> **Gemini**: 주요 Python 코드에서 `Gemini`/`gemini` 연동 **미사용**.  
> **상세 흐름**: `SYSTEM_FLOW.md` · **쇼츠 톤**: `SHORTS_STYLE_GUIDE.md`

---

## 프로젝트명

**TodayDDM**（트렌드 기반 유튜브 쇼츠 자동 생성 파이프라인）

---

## 목적

- 트렌드·플랫폼 신호를 모아 **쇼츠 후보**를 만들고, 선택한 토픽에 대해 **대본 → 에셋 → TTS → MoviePy/ffmpeg 렌더 → (선택) YouTube 업로드**까지 **로컬/WSL 중심**으로 자동화한다.
- **뉴스 요약형**이 아니라 **조회수·반응형 쇼츠**를 코드·프롬프트 수준에서 지향한다（`recommend_hot_topics`, `SHORTS_STYLE_GUIDE.md` 참고）.

---

## 주요 기능

- **트렌드 수집**: `collect` → GPT JSON 후보 → 클러스터·필터 → `state/` JSON
- **GPT 대본·메타**: 훅/beats/ending/cta, scene plan, 패키징 변형 등
- **TTS**: Edge TTS（`edge_tts`）+ 자막 구간 동기화
- **영상 렌더링**: MoviePy 합성 + ffmpeg/ffprobe（장면 추출·검증）
- **Telegram 연동**: 봇에서 WSL로 `todayddm_cli.py` 서브프로세스 실행, 운영 관제 명령·AI 폴백
- **작업 큐**: `job_queue.json` + 워커 잠금（cron + 단일 워커 권장）
- **자동 업로드（선택）**: YouTube Data API OAuth 경로

---

## 핵심 구조

```text
[Telegram 사용자]
    → openclaw_telegram_bot: route_user_message（TodayDDM 명령 우선）
    → run_todayddm_cli_argv → WSL: todayddm_cli.py --mode …
    → todayddm_trend_factory: GPT + Edge-TTS + MoviePy + ffmpeg/ffprobe
    → todayddm_output / todayddm_resources（리포트·run_history）
    → (선택) YouTube 업로드 API

[일반 대화]
    → ask_ai_text → OpenAI API 등（봇 경로）
```

**디렉터리 요약**

```text
todayddm/
├── todayddm_cli.py           # CLI 단일 진입 (--mode)
├── todayddm_trend_factory.py # 트렌드·GPT·자산·렌더·업로드 헬퍼（대형）
├── job_queue.py
├── common.py                 # ffprobe, run_subprocess, JSON
├── hook_scoring.py, pd_reviewer.py, scene_planner.py, …
├── state/, todayddm_resources/

openclaw_automations/openclaw_telegram_bot/
└── telegram_openclaw_bot.py
```

---

## 기술 스택

| 영역 | 기술 |
|------|------|
| 언어 | Python（운영 권장 3.11, `README.md` / `TODAYDDM_PYTHON`） |
| LLM | OpenAI API（`ask_gpt_json` 등） |
| TTS | edge-tts |
| 영상 | MoviePy + ffmpeg CLI + ffprobe |
| 트렌드 | ddgs, requests, (선택) yt-dlp, YouTube Data API |
| 스톡 | Pexels（`collect_broll.py`） |
| 봇 | python-telegram-bot |
| 저장 | SQLite 보조（`db.py`）, JSON 상태 파일 |

---

## 중요 원칙

- **ffmpeg 기반 유지**: 인코딩·메타 읽기·장면 추출은 ffmpeg/ffprobe 계열 유지（MoviePy가 내부 호출하더라도 파이프라인 철학은 동일）.
- **쇼츠 해상도**: 세로 **1080×1920** 목표（`TARGET_W` / `TARGET_H` 및 템플릿 안전영역과 정합）.
- **자동화 우선**: CLI 모드·큐·상태 JSON으로 무인 실행 가능하게 유지.
- **실패 복구 가능**: `write_status`, job 큐 재시도, `quality_report`·run_history 남기기（렌더 실패 시에도 기록 저장 경로 존재）.
- **비밀·키 노출 금지**: `.env`·로그에 API 키/토큰 박제하지 않음（`RULES.md`）.

---

## 상세: 실행·모듈（정본 요약）

1. **수집**: `--mode collect` → `collect_candidates` → GPT 후보 → `state/`
2. **제작**: `--mode make` / `make-queue` → `make_selected` / `job-worker` → `run_one_video`
3. **Telegram**: 콜백·자연어 → CLI argv 또는 `ask_ai_text`

| 파일 | 역할 |
|------|------|
| `todayddm_cli.py` | 모든 `--mode`, `write_status` |
| `todayddm_trend_factory.py` | GPT, 자산, 렌더, 업로드 헬퍼 |
| `job_queue.py` | 큐 등록·워커 잠금 |
| `telegram_openclaw_bot.py` | TodayDDM 브릿지·관제·AI 폴백 |

---

## 상세: 렌더·검증（요약）

- MoviePy `write_videofile` + `ffmpeg_params`（예: `libx264`, `yuv420p`, `+faststart`）.
- 최종 파일은 **임시 mp4 → `validate_rendered_mp4`（ffprobe + 짧은 ffmpeg 디코드 스모크）→ 본 경로 교체** 패턴（`atomic_write_videofile`）.
- **렌더 검증**: 용량만이 아니라 재생 가능성（스트림·duration·최소 용량 등）. 임계값은 `RENDER_VALIDATE_MIN_BYTES` 등 환경 변수로 조정 가능.

---

## 상세: 환경 변수（이름만·값은 문서에 쓰지 않음）

- `todayddm_trend_factory.py`: `OPENAI_API_KEY`, `PEXELS_API_KEY`, `YOUTUBE_API_KEY`, `OUTPUT_DIR`, `RESOURCE_DIR`, `SAFE_TEMP_DIR`, TTS, yt-dlp, 자막·로고, 렌더 검증 관련 등（`os.getenv` 구간 참고）.
- `telegram_openclaw_bot.py`: `TELEGRAM_BOT_TOKEN`, `ALLOWED_CHAT_ID`, `TODAYDDM_PYTHON` 등.

---

## 확인 필요（문서 한계）

- `jobs/*.sh`, `template_assets/` 전수 목록은 여기서 스캔하지 않음.
- CI/CD·Docker 정의는 워크스페이스 기준 **미확인**이면 "확인 필요"로 둔다.

---

*이 파일은 `AI_CONTEXT/README.md`와 함께 **프로젝트 정본 개요**로 사용한다.*
