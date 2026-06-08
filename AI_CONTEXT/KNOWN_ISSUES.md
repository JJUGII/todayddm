# Known Issues（알려진 문제）

> AI가 **같은 삽질을 반복하지 않도록** 미리 아는 제약·결함을 기록한다.  
> 각 항목: **현상** → **원인 추정** → **영향** → **대응·방향**

---

## 사용법（AI용）

- 수정/디버깅 전 **본 문서 + CURRENT_STATUS.md**를 훑는다.
- 동일 증상이면 새 추측보다 **기존 대응**을 우선한다.
- 재현된 새 버그는 **날짜·모드·로그 한 줄**을 덧붙여 누적한다.

---

## 1. 대형 단일 모듈（`todayddm_trend_factory.py`）

- **현상**: 트렌드·GPT·자산·렌더·업로드가 한 파일에 집중（수천 줄）.
- **원인 추정**: 기능 점진 누적.
- **영향**: 회귀·리뷰 비용·머지 충돌.
- **대응**: 논리 단위로 **단계적** 모듈 추출; **CLI 동작 불변**（TODO HIGH）.

---

## 2. ffmpeg 호출 분산

- **현상**: `extract_scene_clip`, MoviePy `ffmpeg_params` 등 여러 곳에 인자 분산.
- **영향**: 프리셋 변경 시 다점 수정, 에러 메시지 불일치.
- **대응**: 공통 래퍼 모듈（예: `ffmpeg_utils.py`）로 이전（TODO HIGH, RULES.md）.

---

## 3. MoviePy 메모리·안정성

- **현상**: 다층 `CompositeVideoClip` 합성.
- **영향**: 긴 영상에서 OOM·느린 GC; 렌더 실패 시 `write_status` 기록.
- **대응**: `clip.close()`·임시 파일 정리·해상도/길이 상한 검토.

### 3.1 mitigated 1차: 명시적 GC 강제 (2026-05-28)

- **점검 결과**: `build_shorts_video` 의 finally 블록은 이미 `audio.close()`, `base.close()`, `final.close()`, `final_audio.close()`, `for clip in base_clips: clip.close()` 를 호출. `final.close()` 는 MoviePy 1.0.3의 CompositeVideoClip.close가 내부 clips를 재귀 close 하므로 자막·템플릿·로고 ImageClip들도 함께 닫힘. 실제 누수의 본질은 close() 후에도 ffmpeg reader buffer 해제가 늦어 Python GC가 reference 회수까지 시간을 끄는 것.
- **변경**: `import gc` 추가 + 두 지점에서 명시적 GC:
  - `build_shorts_video` finally 끝 (close 직후): `gc.collect()`
  - `run_one_video` 성공 return 직전: `gc.collect()`
- **동작 변경**: 0 (semantic 불변, 영상당 추가 시간 < 0.1초).
- **남은 작업**:
  - `fit_video_clip` 의 `raw = VideoFileClip(path)` 명시 close: 반환 clip이 같은 reader를 공유하므로 잘못 close하면 렌더 깨짐. 다음 라운드 후보.
  - `concatenate_videoclips`/`CompositeVideoClip` 중간 합성을 `contextlib.ExitStack`으로 묶기: ownership 재설계 필요. 다음 라운드 후보.

### 3.2 효과 측정 방법 (운영자 가이드)

job-worker가 연속 N편 영상을 만들 때 RSS(상주 메모리)를 시계열로 관찰해 변화를 확인합니다.

**방법 A — `ps` 시계열 (간단)**:
```bash
# 워커 PID 잡고 1분 간격으로 RSS(KB) 기록
PID=$(pgrep -f "todayddm_cli.py.*job-worker" | head -1)
while kill -0 $PID 2>/dev/null; do
  echo "$(date +%s) $(ps -o rss= -p $PID)" >> /tmp/todayddm_rss.log
  sleep 60
done
```
패치 전후 동일 영상 N편 작업으로 비교. 누수 있으면 RSS가 단조 증가, 없으면 톱니파 형태로 회수.

**방법 B — `tracemalloc` (정밀)**:
`run_one_video` 시작·끝에 snapshot을 찍어 차이만 로그. 환경 변수 `TODAYDDM_MEMORY_TRACE=true` 설정 시 활성화하는 형태를 도입할 수 있음(추후 후보). 활성 시 ~10% 오버헤드.

기준선 데이터가 모이면 3.1의 보류 항목(`fit_video_clip` raw close / ExitStack)을 결정.

---

## 4. Windows에서 `fcntl` 부재（`job_queue.py`）

- **현상**: `fcntl` 없으면 분기.
- **영향**: Windows 네이티브에서 파일 잠금 기반 단일 워커가 약해질 수 있음.
- **대응**: **WSL 운영 문서화** 또는 Windows 대체 잠금.

---

## 5. Telegram ↔ WSL 경로 가정

- **현상**: `TODAYDDM_DIR` 등 홈 경로·UNC 패턴 의존.
- **영향**: 다른 머신에서 즉시 실패 가능.
- **대응**: 환경 변수화（TODO HIGH）.

---

## 5b. macOS vs `requirements-runtime-lock.txt`

- **현상**: lock 파일에 `nvidia-*`, `cuda-*`, `triton` 등 **Windows/Linux CUDA** 휠이 포함될 수 있음.
- **영향**: `pip install -r requirements-runtime-lock.txt` 가 macOS에서 실패하거나 부적합한 torch 스택을 끌어옴.
- **대응**: macOS에서는 **`requirements-macos.txt`** + `requirements-broll.txt` 사용（README macOS 섹션）.

---

## 6. AI 응답·JSON 파싱 불안정

- **현상**: GPT JSON 스키마 위반·타임아웃.
- **영향**: 빈 후보·collect 중단.
- **대응**: 재시도·스키마 검증·사용자 메시지 명확화.

### 6.1 mitigated: ask_gpt_json 재시도 + 스키마 검증 (2026-05-28)

- **변경**: `ask_gpt_json(..., max_attempts=2, required_keys=None)`. 트랜션트 오류·JSON 파싱 실패·스키마 부족 시 0.5~1.0s 백오프로 재시도. 최종 실패 시 명확한 한 줄 경고.
- **적용 호출자**: 핫토픽 추천(`required_keys=["topic_candidates"]`), 본대본 작성(`required_keys=["script_lines"]`). 나머지 호출자는 기본 재시도만.
- **남은 리스크**:
  - `gpt-4o` 본대본 호출은 한 번에 ~10초 걸리므로 재시도 1회 시 영상당 worst-case 추가 시간 ~20초. night-render-test는 영향 미미.
  - `required_keys` 검증은 top-level 키 존재·비어있지 않음만 본다. 중첩 스키마(예: `script_lines[i]`이 str인지)는 caller가 별도 방어 필요.
  - openai-python 예외 분류는 안 함(broad except). 영구 오류(잘못된 API 키·400 BadRequest)도 재시도하지만 빠르게 두 번 실패해 fallback. 영향 없음.

---

## 7. YouTube 다운로드·저작권 스위치

- **현상**: 일반 YouTube 다운로드는 `.env`로만 활성화 등.
- **영향**: 설정 오해 시 스톡만 쓰이거나 다운로드 실패.
- **대응**: 운영 문서에 플래그 표 + 로그 점검.

### 7.1 mitigated: 활성 게이트 변수명 정리 + deprecated 변수 가시화 (2026-05-28)

- **사실 관계**: `todayddm_trend_factory.py` 라인 410–412의 `ENABLE_YOUTUBE_CC_SEARCH` / `ALLOW_YOUTUBE_CC_DOWNLOAD` / `ALLOW_YOUTUBE_PUBLIC_DOWNLOAD` 세 변수는 정의만 있고 코드에서 한 번도 참조되지 않음. 실제 자동 B-roll 다운로드 게이트는 `ENABLE_YTDLP_SEARCH_DOWNLOAD` + `ALLOW_NON_CC_PLATFORM_AUTO_USE` (line 3899, `download_youtube_by_search` 진입부)이며, 업로드는 `UPLOAD_TO_YOUTUBE` (line 8037).
- **대응**:
  1. 라인 410–412에 deprecated 주석 + 실제 게이트로 redirect 표기 (정의는 유지 — `.env` 호환).
  2. `_yt_dlp_search_candidates()` / `download_youtube_original_ytdlp()` 진입부에서 lazy `_announce_youtube_gates_once()` 호출. 활성 게이트 값과 deprecated env var 사용 여부를 `[config]` 로 1회 출력.
  3. `.env.example`에 YouTube 게이트 섹션 + deprecated 변수 표기.
- **남은 리스크**: `download_youtube_video(url, ...)` (line 3975)는 호출자가 없는 dead function. 향후 누가 다시 부르면 게이트를 우회. 사용 시 가드 추가 필요. `download_youtube_original_ytdlp` (line 8089)는 `popular-shorts-analysis` CLI 모드 전용 + 사용자 명시 호출이므로 별도 게이트 추가 안 함 (운영 정책 결정 시 재검토).

---

## 8. 런타임 관측 이슈（누적용）

- **현상**: 외부 이슈 트래커 없음.
- **대응**: 재현 시 본 섹션에 **날짜·로그·모드**로 추가.

### 8.1 해소됨: 정상 mp4가 `렌더링 결과 파일 용량 비정상`으로 실패（2026-05-13）

- **원인**: 최소 3MB 용량 강제.
- **대응**: ffprobe·ffmpeg 스모크 + 기본 최소 500KB（`RENDER_VALIDATE_MIN_BYTES`）.

### 8.2 장시간 작업 로그（의도적 증가）

- **현상**: `heartbeat_while` / `pline`으로 stdout·야간 테스트 로그 줄 수가 늘어남.
- **대응**: 멈춤 오해 방지용（관제성 우선）; 간격 조정은 `pipeline_progress.py`에서.

### 8.3 해소됨: `broll-retag` 2회차에서 `asset_stat_sig` 있는 raw가 `new_file`로 처리（2026-05-13）

- **원인**: 저장 `local_path`가 stock 기준 상대(`raw/...`)일 때 `Path(lp).resolve()`가 프로젝트 cwd 기준으로 잘못 해석되어 `_is_under_raw` 실패 → `existing_raw_by_key` 미등록·동일 키가 `raw_keys`와 불일치 → pass-through에 raw 행이 대량 포함·중복.
- **대응**: `_resolve_index_media_path` + `normalize_asset_key`를 stock 기준 POSIX 상대 키로 통일; raw 원본은 pass-through 제외（디스크에 없는 인덱스만 `orphan_raw_rows`）.

### 8.4 해소됨: macOS venv에서 `yt-dlp`/`ffprobe`를 못 찾음（2026-05-16）

- **증상**: `python -m yt_dlp --version`은 성공하지만 `ensure_ytdlp_available()`은 실패. 실제 `make --select 1`은 렌더 후 `FileNotFoundError: ffprobe`로 실패.
- **원인**: macOS venv의 `bin/python` symlink를 `Path(sys.executable).resolve()`로 따라가 base Homebrew Python을 실행해 venv site-packages를 잃음. 또한 Cursor/GUI 실행 환경 PATH에 `/opt/homebrew/bin`이 없어 `ffmpeg`/`ffprobe`가 누락됨.
- **대응**: `todayddm_trend_factory.ensure_ytdlp_available()`는 `sys.executable` 원본 경로를 사용. `common.run_subprocess()`는 Homebrew bin을 PATH에 보강하고 `ffmpeg`/`ffprobe`를 해석.

### 8.5 해소됨: macOS `.env`에 WSL asset path가 남아 템플릿 미적용（2026-05-16）

- **증상**: 렌더는 성공하지만 로그에 `/home/jjugii/.../template_assets/shorts_template.png`가 없다고 출력되고, `quality_report`에서 `template_applied=false`, `black_frame_ratio=1.0` 발생.
- **원인**: `.env`에 WSL 절대 경로가 남아 macOS에서 존재하지 않는 파일로 평가됨. 템플릿 미적용으로 상하단 검정 영역이 남고, 일부 B-roll 자체도 어두움.
- **대응**: `.env`는 직접 수정하지 않음. macOS에서 존재하지 않는 ENV asset path는 repo 내부 fallback으로 처리하고, README/`.env.example`에 macOS용 경로 예시를 추가. `quality_checker`는 full/center/top/bottom luminance와 `center_black_frame_ratio`를 기록해 원인을 구분.

---

## 9. Telegram 업로드·메시지 길이 제한

- **현상**: `trim_message`, `split_long_message`（예: 3500 근처）.
- **영향**: 긴 CLI stdout 잘림.
- **대응**: 파일 전송 또는 분할 정책 통일.

### 9.1 mitigated: 정책 명확화 + limit 완화 (2026-05-28)

- **점검 결과**: 봇의 `reply_text` / `bot.send_message` 120+ 호출 사이트를 전수 grep + 라인별 점검. **Telegram 4096 하드 리밋을 위반할 수 있는 호출은 0개**. 모든 동적 출력은 `trim_message`(상한, 기본 4000) 또는 `split_long_message`(분할, 기본 4000)로 보호됨. prefix는 전부 ≤ 23자라 합쳐도 ≤ 4023 < 4096.
- **정책 의도 차이를 docstring으로 명시**:
  - `trim_message`: **tail-only 정책**. 마지막 N자만 보존(로그·상태 등 최근 정보 우선).
  - `split_long_message`: **full-content 정책**. 전체를 청크로 분할(후보·이력 등 빠짐없이 전달).
- **limit 3500 → 4000 완화**: 4096 대비 96자 안전 마진 유지하면서 청크 수를 줄임. 호출자 변경 0(시그니처 호환).
- **남은 검토 항목**:
  - 매우 긴 출력(예: 12,000자 이상 quality_report)은 여전히 silent truncate. 필요하면 미래에 `safe_reply_long(..., filename=...)` 헬퍼 + 파일 첨부 fallback 도입(현 단계는 보류).
  - `ask_ai_text` 합성 경로(line 1107~) 자체는 잠재적으로 long string을 만들지만 최종 송신 직전 `trim_message → split_long_message`를 거치므로 안전.

---

## 10. 조회수형 길이 상향 vs 레거시 휴리스틱

- **현상**: 목표 길이 35~58초로 올렸으나 일부 pacing 휴리스틱은 구간 혼합.
- **대응**: `scene_planner` + `todayddm_scene_analyzer` + `quality_checker`를 함께 보며 재튜닝.

---

## 11. Telegram 관제 라우팅 복잡도

- **현상**: `route_user_message` 분기 대량 증가.
- **영향**: 키워드 충돌·우선순위 회귀.
- **대응**: 트리거 사전 + 핸들러 맵으로 단계적 리팩터링; 스모크 테스트.

---

*런타임 이슈는 운영 로그와 함께 이 문서를 보강할 것.*
