# TodayDDM

## Python 런타임 (운영: **3.11** / **`venv311`**)

- TodayDDM·크론·`jobs/*.sh`·Telegram 봇의 `TODAYDDM_PYTHON` 기본값은 **`venv311`**(Python 3.11)을 가정합니다. 기존 **`venv/`**(3.10)은 삭제하지 않고 보관합니다.
- **`migrate_to_venv311.sh`**: `venv`에서 `pip freeze` → `requirements-runtime-lock.txt` 저장 → `python3.11 -m venv venv311` → 동일 패키지 재설치 → `job-queue` / `broll-summary` / `py_compile` 및 `FutureWarning` 스모크.

```bash
cd "/Volumes/JJU/#Project/Mac/todayddm"
chmod +x migrate_to_venv311.sh
./migrate_to_venv311.sh
```

`python3.11`이 없을 때 (Ubuntu/WSL):

```bash
python3.11 --version
sudo apt update
sudo apt install -y python3.11 python3.11-venv
```

### macOS

- **의존성**: `requirements-runtime-lock.txt`는 Windows(CUDA)용 freeze이므로 **사용하지 마세요.** 대신 `requirements-macos.txt` + `requirements-broll.txt`를 사용합니다.
- **시스템**: `brew install python@3.11 ffmpeg` 후 `python3.11 -m venv venv311` → `source venv311/bin/activate` → `pip install -r requirements-macos.txt` → `pip install -r requirements-broll.txt`.
- **경로/폰트**: `todayddm_trend_factory.py`는 macOS에서 기본 임시 디렉터리·시스템 한글 폰트(Apple SD Gothic Neo 등)를 사용합니다. 로고는 `LOGO_PATH` 또는 `template_assets/logo.png`가 있을 때만 적용됩니다.
- **`.env` 정리**: WSL 경로(`/home/...`)가 남아 있으면 macOS에서는 해당 파일을 찾을 수 없습니다. `.env`를 직접 커밋하지 말고, `LOGO_PATH`, `CUSTOM_FONT`, `SHORTS_TEMPLATE_PATH`는 비워 두거나 `template_assets/...`, `myfont.ttf`처럼 현재 워크스페이스 기준 경로를 사용하세요. 예시는 `.env.example`을 참고합니다.
- **템플릿**: `template_assets/shorts_template.png`가 없으면 렌더는 계속 진행되지만 상하단 프레임 템플릿이 적용되지 않습니다. 템플릿이 없고 검은 여백이 많은 영상은 `quality_report`에서 `black_frame_ratio` 경고가 날 수 있습니다.

### crontab에서 `venv` → `venv311` 일괄 치환 (선택)

백업 후 치환:

```bash
cd "/Volumes/JJU/#Project/Mac/todayddm"
TODAYDDM_DIR="$PWD" bash apply_crontab_venv311.sh
```

또는 저장소의 `apply_crontab_venv311.sh`를 사용할 수 있습니다.

---

## 후보 topic clustering (중복 제거)

`collect` 직후 `filter_viral_topics` 통과 후보에 대해 **유사 이슈 병합** 후 최종 `TOTAL_RECOMMEND_TOPICS`개를 고릅니다.

- 유사도: `rapidfuzz`(선택, 없으면 `difflib` 대체) `ratio` / `token_set_ratio`, 키워드 겹침(≥2), URL 호스트 동일 보조.
- 제목 정규화: 조사·특수문자·약한 접미어(`논란`, `사과` 등) 제거 후 비교.
- 클러스터당 **대표 1건**(종합점수·소스·수익·최신성·제작 가능 프록시) + **diversity** 순서.
- 디버그: `python todayddm_cli.py --mode candidate-clusters` (저장된 `latest_candidates.json` 기준 클러스터 출력)
- 민감도 조절(선택): 환경 변수 `TOPIC_CLUSTER_SIM_THRESHOLD`(기본 80), `TOPIC_CLUSTER_MIN_KEYWORD_OVERLAP`(기본 2)

---

## 작업 큐 `job-worker` (cron)

크론이 **1분마다** 같은 명령을 돌리면, 이전 `job-worker`가 끝나기 전에 다음 프로세스가 또 뜰 수 있습니다.  
큐에 `running`이 중복·고착되지 않도록 **쉘에서 `flock`으로 한 번에 하나만** 실행하는 것을 권장합니다.

### 권장 crontab 예시

`flock -n`: 잠금을 못 잡으면 **즉시 종료**(중복 worker 없음).

```cron
# 매분: 이미 돌아가는 job-worker가 있으면 이번 분은 스킵
* * * * * TODAYDDM_DIR="/Volumes/JJU/#Project/Mac/todayddm" PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" flock -n /tmp/todayddm_job_worker.cron.lock bash -lc 'cd "$TODAYDDM_DIR" && "$TODAYDDM_DIR/venv311/bin/python" todayddm_cli.py --mode job-worker >>"$TODAYDDM_DIR/logs/job_worker.log" 2>&1'
```

- 경로·사용자명은 환경에 맞게 바꿉니다.
- `venv311` 대신 시스템 `python3.11`만 쓰는 경우 명령만 조정하면 됩니다.
- macOS 기본 환경에는 Linux `flock` 명령이 없을 수 있습니다. `jobs/todayddm_night_render_test.sh`는 `flock`이 있으면 사용하고, 없으면 `state/night_render_test_cron.lockdir` mkdir 기반 atomic lock으로 fallback합니다. fallback lock은 `pid` 파일을 기록하고 정상 종료 시 자동 제거합니다.

### Python 쪽 방어 (`todayddm_cli.py --mode job-worker`)

- 시작 시 **오래된 `running`** 을 `failed`로 돌리는 **stale reclaim** (기본 **90분** 이상이면 정리).
- 환경 변수로 조정: `JOB_WORKER_STALE_MINUTES` (정수, 분).
- **fcntl** 파일 잠금 (`todayddm_resources/jobs/job_worker_singleton.flock`) + 기존 PID 기반 `job_worker.lock`.

### `job-queue` / `job-clear` / `job-clear-history` / `job-reset-running`

- **`job-queue`**: 대기·실행(active)과 이력(history)을 구분해 표시합니다. 이력은 기본 최근 10건만 (`--history-limit N`, `--all-history`).
- **`job-clear`**: `queued` / `cancelled` 만 제거합니다. **이력(success/failed)은 남습니다.** `running` 은 건드리지 않습니다.
- **`job-clear-history`**: `success` / `failed` / `cancelled` **이력만** 삭제합니다. `queued` / `running` 은 유지합니다.
- 워커가 죽어 `running` 이 남은 경우: **`job-reset-running`** 으로 `running` → `failed` 한 뒤, 필요하면 **`job-retry-failed`** 로 다시 큐에 넣습니다.

```bash
python todayddm_cli.py --mode job-queue
python todayddm_cli.py --mode job-queue --history-limit 5
python todayddm_cli.py --mode job-queue --all-history
python todayddm_cli.py --mode job-clear-history
```

### 전체 중지 (Telegram `/stop_all` 등)

프로세스 종료 후 **`job-reset-running`** 을 호출해 큐에 남은 `running` 을 정리합니다.
