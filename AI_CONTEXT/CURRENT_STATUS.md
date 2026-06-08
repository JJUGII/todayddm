# Current Status（현재 상태）

> **원칙**: 실제 코드에 구현된 동작만 "가능"으로 표기. 런타임에서 검증하지 않은 항목은 **확인 필요**.  
> **git 이력**: 이 문서에 자동 `git log` 반영은 하지 않음（수동 갱신）.

---

## 한눈에（새 채팅·우선 읽기）

### 완료

- **2026-06-07 — Patch #81 (deep-research 검증 기반 PD/대본 리팩토링)**: 사용자 요청 "자체적으로 분석하지말고 전문가들의 자료를 찾아서 더시 기준을 만들어봐" → deep-research workflow (105 agents · 588 tool uses · 검증된 claim 8건/refute 15건 탈락) 결과를 코드에 반영. **#81-A `pd_reviewer.py` 전체 리팩토링**: 시작 70(↓78), 통과 50(.env), 새 항목 HOOK_STRENGTH(-25~0) + CLIMAX_LAST(-15~0) + TOPIC_DENSITY(-10~0) + FATAL 3종(메타발화/토픽부정/크롤링메타) 신설. 삭제: asset_ready_score 감점·comment_trigger·retention_device·첫 문장 8자 미만 -12. 검증 출처: YouTube Korea 공식 / Esquire Korea / Opus.pro 3.3B 분석 / Socialinsider 2025 / support.google.com/youtube/answer/11914225. **#81-B `write_script_simple` prompt**: hook-early + climax-last 검증 원칙 + 절대 금지 메타(나무위키/CC BY-NC-SA/reCAPTCHA/공개 문서에는) 명시 — 기존 simple 경로가 forbidden 80개 우회해서 메타가 통과한 문제(오동지 2026-06-06 영상) 차단. **정량 검증**: 오동지 영상 → 35점 + skip + FATAL "나무위키 메타 노출" ✅. 좋은 대본(금리 인하) → 60점 + make ✅. py_compile OK. caveat: 학술 동료심사 자료 없음·정확한 가중치는 채널 데이터로 A/B 보정 필요. 자세한 내용: `AI_CONTEXT/SHORTS_STYLE_GUIDE.md` §3 + `~/.claude/projects/-Volumes-JJU--Project-Mac-todayddm/memory/render_quality_patches_2026_06.md` 2026-06-07 entry.
- **2026-06-01~02**: 사용자 피드백 기반 영상 품질 패치 누적 17건 (Patch 4-1 ~ 17.5). 핵심 영역 4가지 — (1) **외국 영상 차단**: 시각 쿼리 토픽 prefix 강제(#5), YouTube 제목 한국어 매칭 강제 + 임계 4(#7), Pexels 한국어 토픽 시 skip + local_stock `pexels_*` 전체 차단(#9·#13·#14), **macOS NFD → NFC 정규화**(#12, 한국어 path 매칭의 진짜 원인). (2) **대본 톤**: 격식체 + 해요체 허용·반말(~다) 차단(#6), Hook 클리셰·명사 종결 차단(#4-1), 사용자 모범 예시 2건(서소문·틱톡) GPT 프롬프트 주입 + 연결어미·회고 톤·사실 누진 규칙(#8), 후처리 cta append 격식체 가드(#4-3). (3) **반복 차단**: 단어 4회+/문장 Jaccard 0.6(#4-2), `_scene_dir_source_id` wrapper로 `scenes/s_xxx/` 단위 정규화(#15, broll_selector import 실패 + path 단위 ID 동시 fix), per-source 최대 2회 + recent 3컷 sliding window(#17.5). (4) **인프라**: `ask_gpt_json` 재시도+스키마(#6), Edge TTS 재시도(#10), GC 명시 호출(#3). 최종 검증: "에스파 LEMONADE" 영상 — 15컷/9 unique source/한 source 최대 13% 점유/11.7MB/PASS Grade C. 사용자 만족 시점에 세션 일시 중단.
- **2026-05-28**: KNOWN_ISSUES #3 mitigation 1차 — `todayddm_trend_factory.py`에 `import gc` 추가 + 두 지점에 명시적 `gc.collect()` 호출(① `build_shorts_video` finally 끝, 모든 .close() 직후 ② `run_one_video` 성공 return 직전). MoviePy 1.0.3은 `CompositeVideoClip.close()`가 내부 clips를 재귀 close 하지만 ffmpeg reader buffer 해제·Python reference 회수 지연으로 job-worker 장기 실행 시 RSS 누적이 발생함을 확인. close() 직후 GC 강제로 reference 회수를 앞당김. 동작 변경 0, 영상당 추가 시간 < 0.1초. KNOWN_ISSUES.md #3.2에 RSS 시계열 측정 가이드(`ps` / `tracemalloc`) 부기. `fit_video_clip` raw clip 명시 close 및 ExitStack 도입은 ownership 재설계 위험으로 다음 라운드 후보. `py_compile` OK.
- **2026-05-28**: KNOWN_ISSUES #9 mitigation — Telegram 봇의 `reply_text`/`bot.send_message` 120+ 호출 사이트 전수 점검. **4096 한도 초과 가능 케이스 0건 확인**. `trim_message`/`split_long_message`에 정책 의도 docstring(tail-only vs full-content) 명시 + `_TELEGRAM_TEXT_LIMIT_DEFAULT=4000` 상수로 분리 + limit 3500→4000 완화(prefix 합산 ≤ 4023 < 4096 검증). 호출자 시그니처 호환 100%. 매우 긴 출력의 silent truncate는 잠재 보류(미래 `safe_reply_long` 파일 첨부 fallback 후보). `py_compile` OK.
- **2026-05-28**: KNOWN_ISSUES #6 mitigation — `ask_gpt_json` 시그니처에 `max_attempts: int = 2`(기본 1회 재시도) + `required_keys: Optional[List[str]] = None`(필수 top-level 키 검증) 추가. 트랜션트 OpenAI 오류·JSON 파싱 실패·스키마 부족 시 0.5~1.0s 백오프로 재시도, 최종 실패 시 `⚠️ GPT JSON 모든 시도 실패 [role] → fallback 사용 (마지막 오류: ...)` 한 줄 경고. 두 핵심 호출자(`recommend_hot_topics` line 1327 `required_keys=["topic_candidates"]`, `write_viral_shorts_script` line 3341 `required_keys=["script_lines"]`)에 스키마 검증 적용. 나머지 4개 호출자는 시그니처 변경 0이지만 기본 재시도 1회 자동 적용. `script_sentence_completion.finalize_shorts_script`가 `ask_json_fn=ask_gpt_json`으로 함수 자체를 넘기는 ending 재생성 경로도 자동으로 재시도 받음. 외부 파일 import 없음 확인. `py_compile` OK.
- **2026-05-28**: KNOWN_ISSUES #7 mitigation — `todayddm_trend_factory.py` 라인 410–412의 `ENABLE_YOUTUBE_CC_SEARCH` / `ALLOW_YOUTUBE_CC_DOWNLOAD` / `ALLOW_YOUTUBE_PUBLIC_DOWNLOAD` 세 변수가 dead variable임을 확인(코드에서 참조 0회). 실제 활성 게이트는 `ENABLE_YTDLP_SEARCH_DOWNLOAD` + `ALLOW_NON_CC_PLATFORM_AUTO_USE` (line 3899) + `UPLOAD_TO_YOUTUBE`. 정의는 `.env` 호환을 위해 유지하되 deprecated 주석 추가, `_announce_youtube_gates_once()` lazy 헬퍼로 YouTube 검색/다운로드 첫 호출 시 활성 게이트 값과 deprecated env var 사용 여부를 `[config]` 로 1회 출력. `.env.example`에 YouTube 게이트 섹션 + deprecated 표기 추가. 동작 변경 0(가시성·문서만 개선). `py_compile` OK.
- **2026-05-24**: Hook multi-segment visual split — TTS/자막 duration 유지, hook line을 1.0~1.8s visual segment로 분할(`split_hook_visual_durations`), segment마다 A-roll 재선택, 어두운 clip hook 제외/감점, start=0 QC 버그 수정. tests 13 OK.
- **2026-05-24**: A-roll First + Visual Rhythm + Dynamic Subtitle Emphasis — `visual_rhythm.py`(hook scoring·clip role·center trim·rhythm QC), `subtitle_emphasis.py`(동적 강조어·stopword만), `hook_visual_history.py`(cross-run hook 감점), `todayddm_trend_factory.py` 통합(clip identity 연속차단·hook history·rhythm meta·`create_subtitle_text_clip`), `quality_checker.py` visual/subtitle emphasis 필드·warn. tests `test_aroll_visual_rhythm`·`test_subtitle_emphasis` OK.
- **2026-05-24**: A-roll First 정책 + 자막·QC — `MIN_AROLL_SCENES_FOR_AROLL_ONLY`/`BROLL_ONLY_WHEN_AROLL_EMPTY`, 컷별 A-roll 독립 선택(source_id 연속 차단 해제·diversity 0.08), scene_broll_plan 우회, B-roll generic -120 감점, `SUBTITLE_SAFE_AREA_SCALE`/`SUBTITLE_FONT_SCALE`/`SUBTITLE_MAX_VISUAL_LINES=3`, quality_report `aroll_coverage_ratio`/`broll_used_*`/`subtitle_fit_pass`. tests 45+ OK.
- **2026-05-24**: Ending QC·B-roll category 3건 수정 — (1) `script_sentence_completion`: ending 판정을 마지막 3줄 zone으로 한정, `script_ending_structure_issue_*` 분리(문법 incomplete와 구조 이슈 분리), `~고 있다` 완결형 인식, article takeaway fallback ending, GPT 실패 시 `ending_applied_article_fallback` (2) `broll_category_index`: social topic **strict_primary** 2단계 풀(20개 social만 우선), category 가중치 +150/-40, social 키워드 확장·`rebuild-broll-category-index` (3) `quality_checker`: structure issue·generic≥0.8 경고. tests 26 OK.
- **2026-05-24**: 한 문장=한 자막·동적 글자 크기 — `_lines_from_sentence_units`(18자 split 제거), `resolve_subtitle_font_and_wrap`로 문장 길이에 맞게 폰트 축소. `FIT_MEDIA_CONTAIN_IN_TEMPLATE` 중앙 영역 contain 복원. — `FIT_MEDIA_CONTAIN_IN_TEMPLATE` 기본 false(1080x1920 cover, 템플릿 overlay). `merge_tts_speech_fragments`로 '동참해'+'보세요' 분절 병합, `_split_long_korean_caption` 동사 연결부 분리 금지, TTS 전 `normalize_script_lines` 재병합. — 대본 프롬프트/QC 반말 반려, `EDGE_TTS_RATE` +24%, `AROLL_ONLY_WHEN_AVAILABLE`·scene_clip A-roll·컷별 `_try_pick_aroll` 우선(B-roll은 A-roll 실패 시만). tests 16+ OK. — `write_viral_shorts_script`에 `article_pack` 전달·`articles[].text` 우선 프롬프트. `_postprocess` 템플릿 주입(훅 교체/rehook/filler) 제거, `MIN_SCRIPT_CHARS` 미달 시 `_expand_script_from_articles` GPT 보강. `script_qc` 범용 상투구 반려. tests `test_script_source_contract.py`. — picked candidate를 `state/night_render_selected_candidate_<stamp>.json` 스냅샷 저장 후 `make_selected_from_snapshot()`으로 렌더(selection CSV/worker 재매칭 제거). `SelectionOutOfRangeError`/`SELECTION_OUT_OF_RANGE` summary 방어. job-worker는 `candidate_snapshot_path` 지원. tests 32 OK.
- **2026-05-24**: 4대 품질 이슈 일괄 수정 — (1) `.env`+cron `USE_PER_UNIT_TTS`/`USE_SUBTITLE_AUDIO_OFFSETS` 활성화 (2) `script_sentence_completion` hang 줄 merge·ending 중복 제거 (3) YouTube A-roll 최대 3컷(`YOUTUBE_AROLL_MAX_CUTS`)·diversity penalty 완화 (4) cross-run B-roll history(`recent_broll_paths.json`, `CROSS_RUN_BROLL_HISTORY_N`)·영상 간 반복 감점. tests 49+ OK.
- **2026-05-24**: yt-dlp 복구 — `python -m yt_dlp` 전용 실행, `--js-runtimes node:/opt/homebrew/bin/node` + `--remote-components ejs:github` + `-f bv*+ba/b` 기본. `source_safety.resolve_ytdlp_node_path()`로 Homebrew node 탐색, night-render JS gate 완화. YouTube A-roll `source_type`/`is_aroll` 메타·quality_report 필드 유지.
- **2026-05-24**: 실인물 A-roll 없음 PD 완화 — `pd_reviewer.py`: YouTube 소스 0+실인물 필요 시 `pd_warning_real_person_aroll_missing`/`visual_substitution_mode=news_generic_replacement`로 렌더 허용(risk/copyright/사건영상필수는 계속 fatal). `todayddm_broll_selector.py`: 뉴스형 대체 B-roll pool(cosplay/idol 등 금지). `quality_checker.py`: real_person 필드·warn. `tests/test_night_render_contract.py` 갱신.
- **2026-05-20**: B-roll category index — topic별 candidate pool 분리(`broll_category_index.py`: economy/politics/social/entertainment/sports/ai_tech/food/disaster/generic). `pick_broll_for_scene` category pool 우선·`rebuild-broll-category-index` CLI·quality_report `topic_primary_category`/`category_mismatch_count`/`generic_fallback_ratio` 등. `tests/test_broll_category_index.py` 7 tests OK.
- **2026-05-23**: 쇼츠 대본 문장 완결성·ending GPT 재생성 — `script_sentence_completion.py`: multi-line flow 검사(조사/접속사 hang), 설명문 비율, `finalize_shorts_script`(fallback CTA 주입 제거, ending 3~5줄 GPT regen), `write_viral_shorts_script` 프롬프트 대화체/완결 규칙 강화. `quality_checker.py`: `script_sentence_incomplete_*`/`script_has_clear_conclusion`/`ending_regenerated`/`explanation_style_ratio`/`conversational style_score`. unittest 47+ tests OK.
- **2026-05-23**: B-roll 다양성·YouTube A-roll·대본 마무리 품질 보강 — `todayddm_broll_selector.py`: 연속 동일 path/source_id 차단, recent stem 감점, `analyze_asset_sequence_diversity`. `todayddm_trend_factory.py`: YouTube A-roll 초반 우선(`_try_pick_youtube_aroll`), `validate_and_fix_script_ending`, selection `source_type`/`is_aroll`. `quality_checker.py`: `repeated_asset_count`/`near_duplicate_asset_count`/`youtube_aroll_*`/`script_*` 필드·warn 시 overall_status=warn. unittest 45 tests OK.
- **2026-05-23**: night-render-test PD 필터 후 0건 대응 — 후보 풀 최소 6건까지 refresh merge, PD empty 시 expanded fallback 1회(topic_pack score≥45·quota hit 시 실인물 후보 deprioritize), `[pd-summary]` 로그·summary JSON 필드(`candidates_before_pd`/`youtube_quota_disabled`/`expanded_fallback_*`/`final_picked_title`). dry-run PASS(포항 무늬오징어 시즌). unittest 40 tests OK.
- **2026-05-21**: 외부 소스 수집 안정화 — `source_safety.py`: unsafe domain blacklist(yasyadong/ydparty/mingky 등), YouTube API 429/quota 시 run-scoped skip+1회 요약 로그, night-render-test yt-dlp JS runtime skip·external failure 요약·traceback 억제, whisper 경고 night-render 비사용 경로 생략. `tests/test_source_safety.py` 추가. unittest 37 tests OK.
- **2026-05-21**: 노조/파업/경제 topic semantic B-roll 필터 — `todayddm_broll_selector.py`: labor_economy_social profile 시 cosplay/dance/wedding/starbucks/연예 등 hard reject·factory/protest/workers 가산·대체 3개 미만 시 `fallback_forbidden_low_confidence`. `quality_checker.py`: `forbidden_broll_count`/`semantic_relevance_warnings`·visual_relevance_score 감점. `tests/test_broll_semantic_filter.py` 단위 테스트.
- **2026-05-21**: night-render-test 야간 자동 실행 요약/lock/Telegram 정리 완료 — `jobs/todayddm_night_render_test.sh`: lockdir 기본·stale lock 자동 정리·중복 시 `SKIPPED_BUSY` summary(exit 2)·python exit code 전파·`TODAYDDM_DIR`/venv311/cron·summary 로그 경로 출력. `todayddm_night_render_test.py`: `logs/night_render_test_summary_*.json`(status·산출물·PD 통계·quality warnings/status_reasons)·Telegram PASS/FAIL/NO_RENDERABLE 구분·video_path 없으면 파일 전송 없음.
- **2026-05-21**: night-render-test 핵심 계약 테스트 추가 완료 — `tests/test_night_render_contract.py` + `tests/test_rhythm_timeline.py` 확장. PD fatal/upload_blocked 필터, `NO_RENDERABLE_CANDIDATE` traceback 억제, quality `warnings=[]`→`pass`, mp4 ffprobe 계약, rhythm `voice_subtitles` `per_line_audio_offsets` 검증을 mock/fixture 기반 unittest로 고정. 공개 API: `filter_candidates_by_pd`, `pd_exclude_reason`, `classify_no_video_last_result`, `resolve_overall_quality_status`, `validate_voice_subtitles_contract`.
- **2026-05-21**: night-render-test PD fatal 후보 제외 — 기본·fallback 후보 선택 전 `critique_video_plan` 미리보기로 `pd_fatal`/`upload_blocked` 후보를 제외(`--force-pd-review` 시만 생략). 렌더 가능 후보 없으면 `NO_RENDERABLE_CANDIDATE`로 traceback 없이 종료. E2E: `todayddm_layered_20260521_001739.mp4` PASS, ffprobe 1080x1920 44.80s, quality `overall_status=pass`, `visual_audio_duration_gap_sec=0.0`.
- **2026-05-20**: quality_report warn 원인 분리 — `warnings=[]`인데 `overall_status=warn`이던 원인은 `quality_grade`가 A가 아니면 무조건 warn 처리하던 로직. 이제 technical `warnings`/`errors`만 overall_status를 결정하고, `quality_grade=B`·`first_3_seconds` 등은 `status_reasons`에 advisory로 기록. `warn_reasons` 필드 추가, 콘솔에 pass/warn/fail과 사유 출력. E2E 검증: `todayddm_layered_20260520_235249.mp4` PASS, `overall_status=pass`, `warnings=[]`, `visual_audio_duration_gap_sec=0.0`, ffprobe PASS(44.80s).
- **2026-05-19**: M1 정보성 쇼츠 대본 프롬프트 교체 및 rhythm 검증 완료 — `write_viral_shorts_script()` 프롬프트를 “훅 → 궁금증 → 문제 → 반전 → 해결 → 예시 → 댓글/저장 유도” 구조로 교체하고, 후처리에서 `script_lines` 우선·CTA 마지막 3줄 유지·generic `beats` 라벨 치환·기본 14~18줄 리듬을 보강. `USE_PER_UNIT_TTS=true`, `USE_SUBTITLE_AUDIO_OFFSETS=true`, `UPLOAD_TO_YOUTUBE=false`, `TODAYDDM_NIGHT_RENDER_TEST=true`, `--send-telegram false` 조건에서 `night-render-test` PASS. 산출물 `todayddm_output/todayddm_layered_20260519_023643.mp4`, ffprobe PASS(1080x1920, 45.13s, video/audio 1/1). `voice_subtitles_20260519_023643.json`: `mode=per_line_audio_offsets`, line timings 15개, 첫 줄 `왜 이렇게 난리일까요`, 중간 재훅 포함, 마지막 CTA 유지. quality_report: `audio_duration_sec=45.11`, `asset_sequence_duration_sec=45.11`, `visual_audio_duration_gap_sec=0.0`, dark/black risk asset 0.
- **2026-05-19**: M0 rhythm macOS 실제 검증 완료 — `USE_PER_UNIT_TTS=true`, `USE_SUBTITLE_AUDIO_OFFSETS=true`, `UPLOAD_TO_YOUTUBE=false`, `TODAYDDM_NIGHT_RENDER_TEST=true`, `--send-telegram false` 조건에서 `night-render-test` PASS. 산출물 `todayddm_output/todayddm_layered_20260519_014759.mp4`, ffprobe PASS(1080x1920, 57.70s, video/audio 1/1). `voice_subtitles_20260519_014759.json`은 `mode=per_line_audio_offsets`, line timings 20개, 마지막 subtitle end 57.44s <= total 57.68s. quality_report: `audio_duration_sec=57.68`, `asset_sequence_duration_sec=57.68`, `visual_audio_duration_gap_sec=0.0`, dark/black risk asset 0. 검증 중 night-render-test 전용으로 local B-roll 캐시 사용·platform manual 후보 검색 생략을 적용했고, rhythm visual gap 로그를 명시 출력하도록 보강.
- **2026-05-16**: B-roll dark/bright 선택 점수 보정 — 최종 asset sequence 선택 경로(`todayddm_broll_selector.pick_broll_for_scene` → `todayddm_trend_factory.choose_asset_for_scene`/line-level placement)에 `black_screen_risk`/`dark_footage`/`very_dark`/`low_brightness` 감점과 `bright_scene`/`saturated_color`/`outdoor_hint` 보조 가산을 적용. `black_screen_risk`는 대체 후보 3개 이상일 때 제외, 부족하면 낮은 점수로 fallback 유지. selection report와 quality report에 dark/bright asset 집계 필드 추가.
- **2026-05-16**: macOS AppleDouble B-roll 제외·quality 판정 보강 — `._*`/`.DS_Store` 등 macOS metadata 파일을 local B-roll indexer/retag/collect index 로드·저장에서 제외. 현재 `todayddm_stock/raw` 기준 media 724개 중 AppleDouble 88개 제외 대상 확인. quality black-frame 샘플은 마지막 fade/tail을 피하고 템플릿 적용 시 중앙 영상 영역 기준을 우선. 성공 산출물의 black-frame 경고 원인은 템플릿 여백이 아니라 중앙 B-roll 자체가 어두운 샘플 다수.
- **2026-05-16**: fallback night-render 실제 검증 성공 — `send_telegram=false`, `UPLOAD_TO_YOUTUBE=false` 조건에서 `night-render-test`가 렌더까지 완료. 산출물 `todayddm_output/todayddm_layered_20260516_183857.mp4`, ffprobe 검증 PASS(1080x1920, 28.67s, audio/video 1/1), Telegram 전송 생략.
- **2026-05-16**: `night-render-test` fallback 후보 개선 — fallback 전 후보 deep preflight/source check를 재시도하고 `can_make=true`를 우선 선택, `can_make=false`는 마지막 수단으로 명확히 로깅. `asset_preflight` 로컬 B-roll 매칭이 top-level 태그·파일명·경로도 보도록 보강. YouTube Data API 오류 로그의 API key redaction 추가.
- **2026-05-16**: `night-render-test` no-render 판정 보강 — `make_selected` 결과가 `skipped_preflight`/`can_make=false` 등으로 `video_path`가 없으면 mp4 검증을 생략하고 `SKIPPED_PREFLIGHT`/`NO_RENDERABLE_CANDIDATE`/`RENDER_FAILED_NO_VIDEO`로 구분. `video_path` 없을 때 Telegram 전송도 생략.
- **2026-05-16**: macOS night-render cron lock 보강 — `jobs/todayddm_night_render_test.sh`가 Linux `flock` 존재 시 기존 방식 사용, 없으면 `state/night_render_test_cron.lockdir` mkdir 기반 atomic lock + `pid` 파일 + EXIT trap 정리로 fallback.
- **2026-05-16**: macOS 운영 스크립트 정리 — `jobs/todayddm_night_render_test.sh`, `apply_crontab_venv311.sh`, `migrate_to_venv311.sh`가 `TODAYDDM_DIR` 우선 또는 스크립트 위치 기준 root를 사용하고 Homebrew PATH(`/opt/homebrew/bin`, `/usr/local/bin`)를 보강. README cron 예시를 현재 SSD workspace 기준으로 갱신.
- **2026-05-16**: macOS 실제 실행 검증 — `moviepy==1.0.3` 고정 후 `candidates` / `preflight` / `make --select 1` 성공. `yt-dlp` 체크가 macOS venv symlink를 `resolve()`해 base Python으로 빠지던 문제 수정, `common.run_subprocess()`가 Homebrew `ffmpeg`/`ffprobe` 경로(`/opt/homebrew/bin`, `/usr/local/bin`)를 보강. 산출물: `todayddm_output/todayddm_layered_20260516_143033.mp4` (`validate_rendered_mp4` 통과, quality `warn`).
- **2026-05-16**: macOS 포팅 1차 — `todayddm_trend_factory.py` 기본값: `SAFE_TEMP_DIR`(비 Windows 시 tempfile 기반), `LOGO_PATH`(Darwin은 `template_assets/logo.png` 또는 비어 있음), `CUSTOM_FONT`(Darwin 시스템 한글 폰트 폴백), 문서·`requirements-macos.txt`(CUDA lock 회피)·`README` macOS 섹션·`KNOWN_ISSUES` 5b·`migrate_to_venv311.sh` Darwin 안내·`telegram_natural_commands` venv311 우선.
- **2026-05-15**: rhythm visual — `USE_PER_UNIT_TTS` 시 자막 1:1 visual 구간(줄 사이 pause 포함)·최소 4.5s 인플레이트/break 제거·오디오 대비 gap 자동 보강·`visual_audio_duration_gap_sec` quality_report.
- **2026-05-14**: M0 rhythm TTS — `todayddm_speech_timeline.py` per-line Edge TTS + pause + audio-offset `SubtitleChunk`; `USE_PER_UNIT_TTS` 시 `run_one_video` STEP 7 분기·`normalize_script_lines` 12줄 제한 해제.
- **2026-05-14**: yt-dlp — venv311 설치 가이드·`requirements-broll.txt` 반영; `ensure_ytdlp_available()`로 프로세스당 1회 검사 후 `sys.executable -m yt_dlp` 우선·없으면 YouTube B-roll 단계 스킵(쿼리별 경고 반복 제거).
- **2026-05-14**: `night-render-test` 콘솔 이중 출력 제거(`tee`에서 `print`+`log_fn` 중복 제거); 야간 모드에서 `SCENE_DETECT_MAX_SOURCE_VIDEOS` 기본 상한·`TODAYDDM_NIGHT_RENDER_TEST`로 scene-detect 대상 축소; `build_scene_clip_assets`가 키워드 상위 local만 scene-detect·`scene_detect_targets` 로그; `scene_manifest.json`에 `source_stat`(size/mtime_ns/path)로 캐시 검증 및 경로 안정 해시 출력 디렉터리(`s_{hash}`).
- CLI 다중 `--mode`（collect, make, make-queue, job-worker, broll-precheck, collect-broll 등）.
- GPT 트렌드 후보 JSON + 후보 클러스터링 + `make_selected` / 작업 큐.
- Edge TTS + 자막 동기화 + MoviePy 렌더 + ffmpeg 장면 추출 + ffprobe.
- PD 검수（`PDReviewBlock`）·훅 스코어（첫 3초）·확장 `quality_report`.
- Telegram 봇에서 TodayDDM CLI 실행·운영 관제 명령（실제 가동은 **배포·토큰 확인 필요**）.
- **2026-05-13**: 렌더 후 `validate_rendered_mp4`를 ffprobe·짧은 디코드 스모크 중심으로 완화; `quality_report_{stamp}.json` 이중 저장; yt-dlp H.264 우선 포맷; 줄 단위 씬 최소 길이 보정.
- **2026-05-13**: 파이프라인 관제용 `pipeline_progress.py`（`pline` / `progress_span` / `heartbeat_while` / `reset_pipeline_clock(silent=)`）+ `scene_planner` 훅·비트별 `[scene-plan]` 로그 + `quality_checker.generate_quality_report` 구간 로그·블랙프레임 샘플링 하트비트 + `split_single_video_asset_to_scenes` / `build_scene_clip_assets` / legacy `build_asset_sequence` 진행 로그 + `night-render-test` 세션용 clock reset（로그 파일에도 한 줄 기록）.
- **2026-05-13**: `broll-retag` **raw/**/*만** 재태깹·preview·비-raw 인덱스 행 pass-through·`normalize_asset_key`·`signature`→`asset_stat_sig` 호환 스킵·`collect_broll` 저장 시 분석 필드 병합 보존.
- **2026-05-13**: `broll-retag` 2회차 증분 스킵 — 인덱스 `local_path`가 stock 기준 상대(`raw/...`)일 때 `Path(lp).resolve()`가 cwd 밖으로 가던 문제를 `_resolve_index_media_path`로 해소; 키는 stock 기준 POSIX 상대로 통일; raw 원본 행은 pass-through에서 제외(삭제된 파일만 `orphan_raw_rows`로 보존).
- **2026-05-13**: `todayddm_trend_factory`에서 `scene_planner.build_scene_plan`을 `build_scene_plan_from_script` 별칭 import로 로컬 2인자 `build_scene_plan`과의 이름 충돌 제거.

### 진행 중

- `todayddm_trend_factory.py` 단일 파일 유지보수 부담（분할은 검토 단계, TODO HIGH）.
- ffmpeg 호출 **중앙 모듈화**（목표, 아직 분산）.
- 봇의 `TODAYDDM_DIR` 등 **경로 환경 변수화**（TODO HIGH）.

### 다음 작업（우선순위 상위）

- `todayddm_trend_factory.py` **논리 단위 분할** 검토（CLI 동작 불변）.
- ffmpeg/ffprobe **공통 래퍼** 도입 검토.
- Telegram 관제 명령 **스모크 테스트** 자동화.

### 현재 주요 문제·리스크

| 항목 | 설명 |
|------|------|
| 긴 렌더 | MoviePy + 다층 합성 시 메모리·시간 증가, broken pipe/OOM **가능**（환경 의존）. |
| 트리거 충돌 | 봇 `route_user_message` 분기 다수 → 자연어 키워드 충돌·우선순위 회귀 **가능**. |
| Windows vs WSL | `fcntl` 미존재 시 잠금 약화; 봇은 WSL bash 전제. **macOS는 fcntl 사용 가능.** |
| 경로 가정 | 봇 내 기본 경로·UNC 변환이 특정 환경에 맞춰져 있음. |

---

## 1. 프로젝트 단계

- **성숙 단계**: CLI + 로컬 리소스 + 작업 큐 + 대형 팩토리 모듈로 **엔드투엔드 쇼츠 자동화** 구성.
- **웹 UI**: 없음（`saas_profiles.py`: "웹 서비스 없음"）.

---

## 2. 구현 완료（코드에 존재）

| 영역 | 상태 | 근거 |
|------|------|------|
| CLI 모드 다수 | ✅ | `todayddm_cli.py` `argparse` |
| 트렌드 수집 + GPT 후보 JSON | ✅ | `collect_candidates`, `recommend_hot_topics`, `ask_gpt_json` |
| 후보 클러스터링 | ✅ | `todayddm_topic_cluster.py` |
| make / make-queue / job-worker | ✅ | `make_selected`, `job_queue` |
| B-roll 사전점검·수집·재태깅 | ✅ | `broll-precheck`, `collect-broll`, `broll-retag` |
| Edge TTS | ✅ | `edge_tts.Communicate` 계열 |
| MoviePy 합성 | ✅ | `CompositeVideoClip` 등 |
| ffmpeg 장면 추출 | ✅ | `extract_scene_clip` |
| ffprobe | ✅ | `common.py`, `todayddm_trend_factory.py` |
| YouTube 업로드 API 준비 | ✅ | 자격·쿼터는 **확인 필요** |
| SQLite 보조 DB | ✅ | `db.py` |
| Telegram 라우팅 + OpenAI 폴백 | ✅ | `route_user_message`, `ask_ai_text` |
| PD 검수·훅 스코어 | ✅ | `pd_reviewer.py`, `hook_scoring.py` |

---

## 3. 동작 가능 기능（조건 충족 시）

- **쇼츠 렌더링**: `OPENAI_API_KEY`, ffmpeg, MoviePy, 소스 경로 등.
- **TTS**: Edge 네트워크·음성 ID **확인 필요**.
- **템플릿**: `SHORTS_TEMPLATE_PATH`, `LOGO_PATH` 등 파일·ENV.
- **업로드**: OAuth 시크릿·토큰·`YOUTUBE_PRIVACY` **확인 필요**.

---

## 4. 불안정·환경 의존

| 항목 | 설명 |
|------|------|
| Windows vs WSL / mac | `fcntl` 미존재 시(Windows 네이티브) 잠금 약화; 봇은 WSL bash 전제. mac은 `requirements-macos.txt`로 설치. |
| 경로 하드코딩 | 봇 `TODAYDDM_DIR` 등. |
| 대형 단일 파일 | `todayddm_trend_factory.py` 회귀 위험. |
| MoviePy + ffmpeg | 임시 파일·코덱 실패 시 예외. |
| job-worker 중복 | 잠금·flock 설정 누락 시 중복 가능. |

---

## 5. 최근 수정 흔적

**마지막 문서 확인일**: 2026-05-13（렌더 검증·quality_report·yt-dlp·씬 길이·Telegram 실패 로그 grep）

---

## 6. 요약 표（운영 체크）

| 질문 | 코드 기준 답 |
|------|----------------|
| Telegram 봇 가동? | 구현 있음; 배포·토큰 **확인 필요** |
| 렌더 파이프? | `run_one_video` 존재 |
| Gemini? | 미연동 |

---

## 7. 2026-05 Shorts 구조·렌더 반영 요약

- 대본 구조 `hook/beats/ending/cta`, `scene_plan`, `tts_emotion_map`, 확장 `quality_report`.
- `validate_rendered_mp4`: ffprobe + 스트림 검사 + ffmpeg 디코드 스모크; 최소 용량 기본 500KB（`RENDER_VALIDATE_MIN_BYTES`）.
- `run_one_video`: 실패 시에도 `quality_report_{stamp}.json`을 output + `run_history`에 저장; 성공 시 run_history 미러.
- yt-dlp: `YTDLP_FORMAT` 기본 H.264/mp4 우선.
- 줄 단위 컷: `LINE_LEVEL_MIN_PLANNED_SECONDS`, 짧은 컷 연속 완화, `MIN_SCENE_CUT_SEC` 기본 3.5초 등.

---

## 8. Telegram 운영 관제

- 야간 렌더 테스트, 아침 보고, 품질·실패 로그, scene/TTS/retention, worker/큐 상태 등.
- 긴 작업 플래그: `NIGHT_RENDER_TEST_RUNNING`, `LONG_TODAYDDM_TASK_RUNNING`.
