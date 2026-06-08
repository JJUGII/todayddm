# Rules（AI·인간 공통 행동 규칙）

> Cursor **Project Rules**에 붙일 요약은 `CURSOR_RULES.txt`를 사용한다.  
> 본 파일은 **구체 규칙·예외·스타일**의 정본이다.

---

## 요약（항상 지킬 것）

- **기존 구조·CLI `--mode` 유지**; 공개 동작 삭제 금지（폐기는 대체+문서 후 major만 검토）.
- **전체 rewrite 금지**（특히 `todayddm_trend_factory.py`）— **필요한 부분만 patch**.
- **ffmpeg 기반·쇼츠 1080×1920 목표** 유지; MoviePy 제거 금지.
- **비밀·키·토큰**을 소스·문서·로그에 넣지 않는다.
- **응답·PR**: 변경 파일 목록, 이유, 영향 범위, 테스트 방법을 적는다.
- **작업 완료 후**: `AI_CONTEXT/CURRENT_STATUS.md`, `TODO.md` 갱신; 새 결함은 `KNOWN_ISSUES.md`.

---

## 1. 절대 준수（Breaking 방지）

1. **기존 CLI `--mode` 및 공개 동작 삭제 금지**  
   - 제거가 필요하면 **폐기 예정 표기 + 대체 모드 + 마이그레이션 문서** 후 major 버전에서만 검토.

2. **환경 변수 이름 변경 금지**  
   - 추가만 허용. 변경 시 `todayddm_trend_factory.py`, `collect_broll.py`, 봇 `.env`, 운영 크론을 **동시** 업데이트.

3. **API 키·토큰·클라이언트 시크릿을 소스·문서에 박제 금지**  
   - 로그에도 출력하지 않는다（이미 `print` 디버그가 있다면 민감 정보 제거）.

4. **에러 처리 생략 금지**  
   - `todayddm_cli.py`는 최상위에서 `traceback`·`write_status` 후 재raise 패턴을 유지한다.

5. **로그/상태 출력 의도적 제거 금지**  
   - `log()`, `write_status`, 봇 `trim_message`/`reply_text` 흐름은 운영 가시성용. 축소 시 대체 수단 필요.

6. **Telegram 응답 구조 급격 변경 금지**  
   - `route_user_message` → `ask_ai_text` 폴백 순서, 콜백 `callback_data` 계약은 호환 유지（변경 시 마이그레이션 명시）.

7. **동작 중인 Telegram 연동 제거 금지**（브릿지·CLI 호출 경로）.

---

## 2. 설계·리팩터링

1. **영향 범위 먼저 분석**  
   - 참조 검색 후 관련 파일을 읽고 변경 범위를 요약한다.

2. **큰 파일 전체 rewrite 금지**  
   - 특히 `todayddm_trend_factory.py`는 **작은 패치**로 나눈다.

3. **단계별 수정**  
   - 한 PR에 "기능 변경 + 대규모 포맷" 혼합 금지.

4. **ffmpeg 명령 중앙 관리（목표）**  
   - 신규 ffmpeg 호출은 **가능하면 한 모듈**에 모으고, 기존 분산부는 점진 이전（KNOWN_ISSUES 참고）.

5. **하드코딩 최소화**  
   - 새 경로·채널명·상수는 환경 변수 또는 `RESOURCE_DIR` 하위 JSON으로（기존 패턴: `saas_profiles`, `job_queue`）.

---

## 3. 테스트·검증

1. **테스트 가능한 형태 유지**  
   - 최소: `python -m py_compile todayddm_cli.py job_queue.py`  
   - 데이터 있을 때: `python todayddm_cli.py --mode job-queue` 등.

2. **변경 후 영향 요약**  
   - PR/커밋 본문에: 터치 파일, 모드, 환경 변수, Telegram 동작 변화.

---

## 4. 현재 코드 스타일（맞출 것）

- **모듈 docstring**: 파일 상단에 역할·환경 변수 bullet（`collect_broll.py`, `job_queue.py` 등）.
- **함수명**: `snake_case`. CLI 모드 문자열은 `argparse`의 `kebab-case`（`job-queue`）.
- **경로**: `pathlib.Path`, `RESOURCE_DIR` / `STATE_DIR` 패턴 우선.
- **비동기**: 봇은 `async def`; TodayDDM CLI는 동기 중심（`edge_tts`는 `asyncio.run` 래핑 구간 존재）.
- **타입**: `from __future__ import annotations` 사용 파일 다수（새 파일도 통일 권장）.

---

## 5. 작업 완료 후 문서（권장）

- `AI_CONTEXT/CURRENT_STATUS.md` — 동작 변화 요약.  
- `AI_CONTEXT/TODO.md` — 완료 체크·신규 항목.  
- `AI_CONTEXT/KNOWN_ISSUES.md` — 새 결함·완화책.

---

## 6. 하지 말 것

- 추측만으로 README에 **존재하지 않는 배포 파이프라인** 기술.  
- Gemini 등 **코드에 없는 API**를 "사용 중"으로 문서화.  
- 사용자 홈 디렉터리 고정 경로를 **새 코드에 추가**（기존 호환용 변경만 최소한）.
