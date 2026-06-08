# SYSTEM_FLOW.md

실제 **파일·함수명** 기준. 세부 분기는 생략 가능한 곳은 `…`로 표시.

---

## A. TodayDDM CLI（배치·크론）

### A1. 트렌드 수집 `--mode collect`

| 단계 | 파일 | 함수·진입 | 입출력（요약） |
|------|------|-------------|----------------|
| 1 | `todayddm_cli.py` | `main()` → `collect_candidates()` | 인: `--keyword`, `--refresh` |
| 2 | 동일 | `write_status` | `state/current_status.txt` 갱신 |
| 3 | `todayddm_trend_factory.py` | `collect_today_trends` | 인: 키워드, 캐시; 출: `trend_pack` dict |
| 4 | 동일 | `recommend_hot_topics` | 인: `trend_pack`; 내부 `ask_gpt_json` |
| 5 | 동일 | `ask_gpt_json` | 인: 프롬프트 문자열; 출: JSON dict |
| 6 | `todayddm_cli.py` | `normalize`, `enrich`, `filter_viral_topics`, `cluster_and_dedupe_candidates` | 후보 리스트 가공 |
| 7 | `todayddm_trend_factory.py` | `save_latest_candidates_file`, `todayddm_cli` `save_json(CANDIDATES_PATH)` | `state/todayddm_candidates.json` 등 |
| 8 | `todayddm_cli.py` | `print_candidates_for_telegram` | stdout 요약 |

### A2. 즉시 제작 `--mode make`

| 단계 | 파일 | 함수 | 입출력 |
|------|------|------|--------|
| 1 | `todayddm_cli.py` | `make_selected(selection, force_preflight, force_pd_review)` | 인: `1,3` 형태 선택 문자열 |
| 2 | `todayddm_cli.py` | `should_skip_for_preflight` → 스킵 시 기록만 | preflight 차단 분기 |
| 3 | `todayddm_trend_factory.py` | `run_one_video(original_no, pipeline_topic, trend_pack, force_pd_review=…)` | 인: 선택 번호·토픽 dict·`trend_pack`; 출: `video_path` 등 dict |
| 4 | `pd_reviewer.py` | `PDReviewBlock` | 제작 중단·스킵 분기（`make_selected`의 `except PDReviewBlock`） |
| 5 | `todayddm_trend_factory.py` 내부 | GPT·에셋·TTS·MoviePy·ffmpeg 조합 | 중간 산출물: 임시 오디오/클립 |
| 6 | `common.py` | `ffprobe_duration`, `run_subprocess` | 메타·외부 명령 |
| 7 | `todayddm_cli.py` | `save_json(LAST_RESULT_PATH)`, `save_latest_make_result`, `write_status` | `state/todayddm_last_result.json` 등 |

### A3. 큐 + 워커

| 단계 | 파일 | 함수 | 입출력 |
|------|------|------|--------|
| 1 | `todayddm_cli.py` | `--mode make-queue` | `enqueue_make_job` |
| 2 | `job_queue.py` | `enqueue_make_job` | `todayddm_resources/jobs/job_queue.json` |
| 3 | `todayddm_cli.py` | `--mode job-worker` | `run_job_worker_with_process_lock(make_selected, …)` |
| 4 | `job_queue.py` | `reclaim_stale_running_jobs`, fcntl/PID lock | running 정리·단일 워커 보장（환경 의존） |

---

## B. 렌더·미디어 서브경로（`todayddm_trend_factory.py`）

| 단계 | 함수（확인된 예） | 기술 | 데이터 |
|------|-------------------|------|--------|
| TTS | `_edge_tts_save`, `_edge_tts_save_with_boundaries` | `edge_tts` | 텍스트 → 오디오 파일 |
| 장면 추출 | `extract_scene_clip` | `ffmpeg` CLI | 소스 mp4, start/end → 클립 mp4 |
| 씬 메타 | `analyze_scene_clip_basic` | OpenCV（선택） | 밝기·모션 휴리스틱 |
| 합성 | 다수 `build_*` / `CompositeVideoClip` | MoviePy | 레이어·자막·로고 |
| 품질 | `hook_scoring.score_first_3_seconds` | 휴리스틱 | `script_lines`, `ctr_pack` |
| 검수 | `pd_reviewer.critique_video_plan` | 휴리스틱 | 실패 시 `PDReviewBlock` |

---

## C. Telegram 봇（`telegram_openclaw_bot.py`）

| 단계 | 함수 | 입출력 |
|------|------|--------|
| 1 | `chat_handler` | `Update.message.text` |
| 2 | `guard` | 허용 채팅 필터 |
| 3 | `route_user_message` | 내부 명령이면 `True` |
| 4a | `_dispatch_slash_command` | `/start`, `/status` 등 → 기존 `start`, `status_command` … |
| 4b | `handle_todayddm_cli_natural_command` | 자연어 → `run_todayddm_cli_argv` |
| 4c | 패턴 매칭 | 로그창·상태·중지·OpenClaw 상태 문구 등 |
| 4d | 운영 관제 명령 | 야간 렌더 테스트, 아침 보고, 품질/실패/scene/TTS/retention/CTA 분석, worker·daily summary·전략 |
| 5 | `ask_ai_text`（폴백） | `OPENAI_API_KEY` 등 |
| 6 | `split_long_message` + `reply_text` | 긴 응답 분할 |

**브릿지**:

- `run_todayddm_cli_argv(argv)` → `bash -lc` / Windows에서는 `wsl bash -lc`로 `cd TODAYDDM_DIR && TODAYDDM_PYTHON todayddm_cli.py …` 실행, stdout 문자열 반환.
- 장시간 명령 중복 방지: Telegram 봇 전역 플래그(`NIGHT_RENDER_TEST_RUNNING`, `LONG_TODAYDDM_TASK_RUNNING`) 사용.

---

## D. YouTube 업로드（선택 경로）

- `todayddm_trend_factory.py`에 `YOUTUBE_SCOPES`, `scheduled_publish_time` 등 업로드·예약과 연관된 심볼 존재.
- 정확한 호출 그래프（어떤 함수가 `MediaFileUpload`까지 도달하는지）는 **해당 파일 내 `upload` 검색으로 확인 필요**.

---

## E. 데이터 아티팩트（대표）

| 산출물 | 위치（기본） |
|--------|----------------|
| 후보 JSON | `state/todayddm_candidates.json`, `LATEST_CANDIDATES_JSON`（팩토리 상수） |
| 상태 텍스트 | `state/current_status.txt` |
| 제작 결과 요약 | `state/todayddm_last_result.json` |
| 작업 큐 | `todayddm_resources/jobs/job_queue.json` |
| SQLite | `todayddm_resources/todayddm.db` |

---

*흐름 추가·수정 시 본 파일과 `PROJECT_CONTEXT.md`를 함께 갱신한다.*
