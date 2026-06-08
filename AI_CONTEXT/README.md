# AI_CONTEXT — AI 운영 문서 시스템

이 디렉터리는 **Cursor / Claude / GPT** 등이 `todayddm` 및 연동 봇을 **장기 유지보수**할 때 참고하는 **단일 진입 문서 허브**입니다.

## 필수 5파일（새 채팅·Project Rules용）

프로젝트 루트 `AI_CONTEXT/`:

```text
AI_CONTEXT/
├── PROJECT_CONTEXT.md   # 설계 철학 + 전체 구조
├── CURRENT_STATUS.md      # 지금 어디까지 됐는지（가장 자주 갱신）
├── TODO.md                # 우선순위 작업 큐
├── KNOWN_ISSUES.md        # 이미 알려진 문제（삽질 방지）
└── RULES.md               # AI·인간 공통 수정 규칙
```

**Cursor Settings → Rules → Project Rules** 에는 [`CURSOR_RULES.txt`](./CURSOR_RULES.txt) 내용을 붙여 넣는 것을 권장합니다（위 5파일을 읽도록 안내）.

추가 참고: [SYSTEM_FLOW.md](./SYSTEM_FLOW.md), [SHORTS_STYLE_GUIDE.md](./SHORTS_STYLE_GUIDE.md)

## 문서 역할

| 파일 | 역할 |
|------|------|
| [PROJECT_CONTEXT.md](./PROJECT_CONTEXT.md) | 프로젝트명·목적·기능·핵심 구조·기술 스택·중요 원칙 + 상세 정본 요약 |
| [CURRENT_STATUS.md](./CURRENT_STATUS.md) | 한눈에(완료/진행/다음/리스크) + 구현 표·최근 반영 |
| [TODO.md](./TODO.md) | HIGH / MEDIUM / LOW 작업 큐 |
| [KNOWN_ISSUES.md](./KNOWN_ISSUES.md) | 구조적 이슈 + **대응** 요약 |
| [RULES.md](./RULES.md) | 요약 + 절대 준수·스타일·금지사항 정본 |
| [SYSTEM_FLOW.md](./SYSTEM_FLOW.md) | 함수·파일 단위 실행 흐름 |
| [SHORTS_STYLE_GUIDE.md](./SHORTS_STYLE_GUIDE.md) | 코드·프롬프트 근거 쇼츠 스타일 |
| [CURSOR_RULES.txt](./CURSOR_RULES.txt) | Cursor Project Rules에 붙여 넣을 단락 |

## 작업 완료 후 업데이트 규칙 (권장)

기능 변경·버그 수정·배포를 마친 에이전트/개발자는 **가능하면** 아래를 갱신합니다.

1. **CURRENT_STATUS.md** — 변경으로 달라진 “동작 가능/불가”, 새 모드·환경 변수, 알려진 제약.
2. **TODO.md** — 완료된 항목 이동·체크, 새 작업 추가.
3. **KNOWN_ISSUES.md** — 새로 확인된 결함·회귀, 재현 조건, 완화책.

`PROJECT_CONTEXT.md` / `SYSTEM_FLOW.md` / `SHORTS_STYLE_GUIDE.md`는 **구조·제품 방향이 바뀔 때만** 수정합니다.

## AI가 가장 먼저 읽어야 할 순서 (권장)

1. `AI_CONTEXT/README.md` (본 파일)
2. `AI_CONTEXT/PROJECT_CONTEXT.md`
3. `AI_CONTEXT/CURRENT_STATUS.md`
4. `AI_CONTEXT/TODO.md`
5. `AI_CONTEXT/KNOWN_ISSUES.md`
6. `AI_CONTEXT/RULES.md`
7. 작업 주제에 따라 `SYSTEM_FLOW.md` / `SHORTS_STYLE_GUIDE.md`

코드 수정 시에는 위 문서만으로 부족하면 **`todayddm_cli.py`**, **`todayddm_trend_factory.py`**, **`job_queue.py`**, (Telegram 관련 시) **`openclaw_telegram_bot/telegram_openclaw_bot.py`** 해당 구간을 직접 읽습니다.

**Cursor IDE**: Project Rules에 [`CURSOR_RULES.txt`](./CURSOR_RULES.txt)를 등록한다.

## 루트 `PROJECT_CONTEXT.md`와의 관계

저장소 루트의 `PROJECT_CONTEXT.md`는 **이 디렉터리로 안내**하는 짧은 포인터로 두는 것을 권장합니다. 상세 본문은 `AI_CONTEXT/PROJECT_CONTEXT.md`를 정본으로 둡니다.
