import os
import re
import json
import shlex
import subprocess
import asyncio
import time
import platform
from pathlib import Path
from datetime import time as dt_time
from zoneinfo import ZoneInfo
from typing import Dict, List, Optional

from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

try:
    from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError
except Exception:
    async_playwright = None
    PlaywrightTimeoutError = Exception

try:
    from openai import OpenAI
except Exception:
    OpenAI = None  # type: ignore[misc, assignment]

load_dotenv(Path(__file__).resolve().parent / ".env")

# ---------------------------------------------------------------------------
# .env 예시 (핵심)
# ---------------------------------------------------------------------------
# TELEGRAM_BOT_TOKEN=...
# ALLOWED_CHAT_ID=...
# AI_PROVIDER=openai
# OPENAI_API_KEY=...
# OPENAI_MODEL=gpt-4.1-mini
#
# 선택 AI_PROVIDER:
#   openai       — 일반 대화·코드 질문: OpenAI API 직접 (기본)
#   openclaw     — openclaw_message.sh (에이전트/레거시)
#   chatgpt_web  — Playwright ChatGPT 웹
#   auto         — OpenAI → 실패 시 웹 → 실패 시 OpenClaw
# ---------------------------------------------------------------------------

_TELEGRAM_BOT_ROOT = Path(__file__).resolve().parent

_PROJECT_ROOT = Path(__file__).resolve().parent
TODAYDDM_DIR_PATH = Path(os.getenv("TODAYDDM_DIR", str(_PROJECT_ROOT))).expanduser().resolve()
TODAYDDM_DIR = str(TODAYDDM_DIR_PATH)
_py = Path(os.getenv("TODAYDDM_PYTHON", str(TODAYDDM_DIR_PATH / "venv311" / "bin" / "python"))).expanduser()
if not _py.is_file():
    _alt = TODAYDDM_DIR_PATH / "venv" / "bin" / "python"
    _py = _alt if _alt.is_file() else _py
TODAYDDM_PYTHON = str(_py)

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ALLOWED_CHAT_ID = os.getenv("ALLOWED_CHAT_ID", "").strip()

# AI_PROVIDER: 일반 대화 기본은 openai (OpenClaw는 /status·에이전트 등에 사용)
# - openai       : OpenAI API 직접
# - openclaw     : WSL OpenClaw 스크립트 (상태·자동화 실행용으로 유지)
# - chatgpt_web  : Playwright로 ChatGPT 웹
# - auto         : OpenAI → ChatGPT 웹 → OpenClaw 순 fallback
AI_PROVIDER = os.getenv("AI_PROVIDER", "openai").strip().lower()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = (os.getenv("OPENAI_MODEL") or "gpt-4.1-mini").strip()
CHATGPT_AUTH_STATE = os.getenv("CHATGPT_AUTH_STATE", "chatgpt_auth.json").strip()
CHATGPT_HEADLESS = os.getenv("CHATGPT_HEADLESS", "true").strip().lower() in ["1", "true", "yes", "y"]
CHATGPT_TIMEOUT_SEC = int(os.getenv("CHATGPT_TIMEOUT_SEC", "120"))
CHATGPT_URL = os.getenv("CHATGPT_URL", "https://chatgpt.com/").strip()
CHATGPT_BROWSER_CHANNEL = os.getenv("CHATGPT_BROWSER_CHANNEL", "chrome").strip()
CHATGPT_PROFILE_DIR = os.getenv("CHATGPT_PROFILE_DIR", "chatgpt_browser_profile").strip()

if not TOKEN:
    raise RuntimeError(".env에 TELEGRAM_BOT_TOKEN이 없습니다.")


# =========================================================
# 전역 상태
# =========================================================

TODAYDDM_WAITING_SELECTION = False
TODAYDDM_RENDERING = False
NIGHT_RENDER_TEST_RUNNING = False
LONG_TODAYDDM_TASK_RUNNING = False
LAST_VIDEO_SENT = ""
TODAYDDM_JOB_START_EPOCH = 0.0
SENT_VIDEO_PATHS = set()
CHATGPT_WEB_LOCK = asyncio.Lock()
CHATGPT_PLAYWRIGHT = None
CHATGPT_CONTEXT = None
CHATGPT_PAGE = None

# 텍스트 메시지별 "최신 요청만 응답" (콜백·장기 제작·전체 중지 등은 사용하지 않음)
USER_REQUEST_SEQ: Dict[int, int] = {}
USER_REQUEST_LOCK = asyncio.Lock()

# chat_handler가 텍스트 라우팅 중일 때만 설정; slash/조회 핸들러가 stale 여부 판단에 사용
TEXT_ROUTE_REQUEST_ID_KEY = "_text_route_request_id"
TEXT_ROUTE_CHAT_ID_KEY = "_text_route_chat_id"


async def next_user_request_id(chat_id: int) -> int:
    async with USER_REQUEST_LOCK:
        current = USER_REQUEST_SEQ.get(chat_id, 0) + 1
        USER_REQUEST_SEQ[chat_id] = current
        return current


def is_latest_user_request(chat_id: int, request_id: int) -> bool:
    return USER_REQUEST_SEQ.get(chat_id, 0) == request_id


def _stale_text_route_skip(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    """
    텍스트 라우트용: 더 최신 텍스트 요청이 있으면 True(이번 응답 생략).
    콜백 등에서 context 키가 없으면 False.
    """
    rid = context.user_data.get(TEXT_ROUTE_REQUEST_ID_KEY)
    cid = context.user_data.get(TEXT_ROUTE_CHAT_ID_KEY)
    if rid is None or cid is None:
        return False
    if int(cid) != int(chat_id):
        return False
    if is_latest_user_request(int(chat_id), int(rid)):
        return False
    latest = USER_REQUEST_SEQ.get(int(chat_id), 0)
    print(f"[STALE] skip request_id={rid} latest={latest}", flush=True)
    return True


# =========================================================
# 기본 유틸
# =========================================================

def is_running_in_wsl() -> bool:
    if platform.system() != "Linux":
        return False

    proc_version = Path("/proc/version")
    if not proc_version.exists():
        return False

    try:
        return "microsoft" in proc_version.read_text(encoding="utf-8", errors="ignore").lower()
    except Exception:
        return False


def is_allowed(update: Update) -> bool:
    if not ALLOWED_CHAT_ID:
        return True

    if update.effective_chat is None:
        return False

    return str(update.effective_chat.id) == ALLOWED_CHAT_ID


def _telegram_bot_repo_path(rel: str) -> Path:
    p = Path(rel)
    return p.resolve() if p.is_absolute() else (_TELEGRAM_BOT_ROOT / p).resolve()


async def guard(update: Update) -> bool:
    if is_allowed(update):
        return True

    target = update.message or update.callback_query.message
    await target.reply_text("허용되지 않은 사용자입니다.")
    return False


def run_shell(command: str, timeout: int = 300, *, cwd: Optional[str] = None) -> str:
    env = os.environ.copy()
    env["TODAYDDM_DIR"] = TODAYDDM_DIR
    work_dir = cwd or TODAYDDM_DIR
    if platform.system() == "Windows":
        shell_command = ["wsl", "bash", "-lc", command]
        work_dir = None
    else:
        shell_command = ["bash", "-lc", command]
    result = subprocess.run(
        shell_command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=work_dir,
        env=env,
    )
    output = ""
    if result.stdout:
        output += result.stdout
    if result.stderr:
        output += "\n[오류/경고]\n" + result.stderr
    return output.strip()


def run_wsl(command: str, timeout: int = 300) -> str:
    return run_shell(command, timeout=timeout)


# Telegram hard limit for a single text message is 4096 chars. We keep a small
# safety margin (limit=4000) so a short prefix like "📡 현재 작업 상태\n\n" can be
# concatenated without exceeding 4096. Callers that compose with a longer prefix
# must pass a smaller `limit` explicitly.
_TELEGRAM_TEXT_LIMIT_DEFAULT = 4000


def trim_message(text: str, limit: int = _TELEGRAM_TEXT_LIMIT_DEFAULT) -> str:
    """tail-only 정책: 마지막 limit자만 반환. 로그·상태처럼 가장 최근 정보가 우선일 때 사용.

    분할이 필요하면 `split_long_message`를 쓰세요. 두 헬퍼는 의도가 다르며,
    어느 쪽도 Telegram 4096 한계를 위반하지 않습니다.
    """
    if not text:
        return "응답 내용이 없습니다."

    if len(text) <= limit:
        return text

    return text[-limit:]


def split_long_message(text: str, limit: int = _TELEGRAM_TEXT_LIMIT_DEFAULT):
    """full-content 정책: 전체 텍스트를 limit자 단위 청크 리스트로 반환. 후보 목록·이력처럼
    빠짐없이 전달해야 할 때 사용. 호출 측은 `for part in split_long_message(text):` 패턴으로
    각 청크를 `reply_text(part)` 합니다.
    """
    if not text:
        return ["응답 내용이 없습니다."]

    return [text[i:i + limit] for i in range(0, len(text), limit)]


def wsl_path_to_windows_unc(linux_path: str) -> str:
    linux_path = linux_path.strip()

    if is_running_in_wsl() or platform.system() != "Windows":
        return linux_path

    if linux_path.startswith("/home/jjugii/"):
        return linux_path.replace(
            "/home/jjugii/",
            r"\\wsl.localhost\Ubuntu-22.04\home\jjugii\\"
        ).replace("/", "\\")

    return linux_path


def open_tail_window() -> None:
    try:
        if platform.system() == "Darwin":
            subprocess.Popen(
                ["bash", "-lc", f"tail -n 80 -f {TODAYDDM_DIR}/logs/make_*.log 2>/dev/null || tail -f {TODAYDDM_DIR}/logs/*.log"],
                cwd=TODAYDDM_DIR,
            )
            return
        if platform.system() == "Windows":
            subprocess.Popen(
                [
                    "cmd.exe",
                    "/k",
                    "wsl",
                    "bash",
                    f"tail -f {TODAYDDM_DIR}/logs/make_*.log",
                ],
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            )
    except Exception as exc:
        print(f"[open_tail_window 오류] {exc}")


# =========================================================
# TodayDDM CLI 자연어 명령 브릿지
# =========================================================

TODAYDDM_CLI = "todayddm_cli.py"

TODAYDDM_BROLL_EMOTIONS = frozenset(
    {"shock", "money", "fear", "panic", "news", "tech", "calm", "stress"}
)


def parse_make_selection_message(text: str) -> Optional[str]:
    """'1번 만들어줘' / '1,3번 만들어줘' → '1' 또는 '1,3' (중복 제거, 1~20)."""
    raw = (text or "").strip()
    m = re.search(
        r"(\d+(?:\s*,\s*\d+)+)\s*(만들어\s*줘|만들어줘|제작해\s*줘|제작해줘|제작|렌더)",
        raw,
        re.I,
    )
    if m:
        parts = [p.strip() for p in m.group(1).split(",")]
        nums = []
        for p in parts:
            if p.isdigit():
                n = int(p)
                if 1 <= n <= 20:
                    s = str(n)
                    if s not in nums:
                        nums.append(s)
        return ",".join(nums) if nums else None
    m2 = re.search(
        r"(\d+)\s*번\s*(만들어\s*줘|만들어줘|제작해\s*줘|제작해줘|제작|렌더|영상\s*만들)",
        raw,
        re.I,
    )
    if m2:
        n = int(m2.group(1))
        if 1 <= n <= 20:
            return str(n)
    return None


def parse_broll_precheck_selection_message(text: str) -> Optional[str]:
    """'1번 B-roll 점검' / '1,3번 브롤 점검' 등."""
    raw = (text or "").strip()
    if not re.search(r"(?:B-roll|broll|브롤)\s*점검", raw, re.I):
        return None
    nums = re.findall(r"\d+", raw)
    out: list[str] = []
    for n in nums:
        k = int(n)
        if 1 <= k <= 99:
            s = str(k)
            if s not in out:
                out.append(s)
    return ",".join(out) if out else None


def _parse_json_object_from_cli_stdout(stdout: str) -> dict:
    s = (stdout or "").strip()
    if not s:
        raise ValueError("empty stdout")
    for line in reversed(s.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    return json.loads(s)


def _fallback_match_todayddm_cli_argv(user_message: str):
    """
    todayddm/telegram_natural_commands.py import 실패 시 최소 동작용 fallback.
    실제 운영에서는 WSL TodayDDM 폴더의 모듈을 직접 import하기 어렵기 때문에,
    봇 코드 안에도 안전 매칭을 넣어둔다.
    """
    text = (user_message or "").strip()
    compact = re.sub(r"\s+", "", text)

    # 후보 목록
    if any(word in text for word in ["후보 다시 보여줘", "후보 보여줘", "후보 목록", "후보 다시", "오늘 후보"]):
        return ["--mode", "candidates"]

    # 최근 제작 영상 목록
    if any(word in text for word in ["오늘 만든 영상 목록", "최근 영상 목록", "제작 영상 목록", "만든 영상 목록"]):
        return ["--mode", "recent-videos"]

    # 운영
    if "오늘 업로드 계획" in text:
        return ["--mode", "channel-plan"]

    if any(word in text for word in ["DB 요약", "운영 DB 요약"]):
        return ["--mode", "db-summary"]

    if any(word in text for word in ["채널 프로필", "현재 채널 프로필"]):
        return ["--mode", "channel-profile"]

    if compact.lower() == "todayddm채널로전환":
        return ["--mode", "switch-profile", "--channel", "todayddm"]

    # 댓글 기반 후속 소재
    if "최근 영상 댓글 후속 소재 뽑아줘" in text:
        return ["--mode", "followups", "--followups-recent"]

    m = re.search(r"댓글\s*기반\s*후속\s*소재\s*뽑아줘\s+([A-Za-z0-9_-]+)", text)
    if m:
        return ["--mode", "followups", "--video-id", m.group(1)]

    # 작업 큐
    if any(word in text for word in ["작업 큐 보여줘", "작업 큐", "큐 상태"]):
        return ["--mode", "job-queue"]

    m = re.search(r"(\d+)\s*번\s*작업\s*취소", text)
    if m:
        return ["--mode", "job-cancel", "--job-index", m.group(1)]

    m = re.search(r"(\d+)\s*번\s*작업\s*먼저", text)
    if m:
        return ["--mode", "job-prioritize", "--job-index", m.group(1)]

    if "다음 작업 먼저" in text:
        return ["--mode", "job-prioritize", "--job-index", "2"]

    if "실패 작업 다시" in text or "실패 작업 재시도" in text:
        return ["--mode", "job-retry-failed"]

    if "전체 작업 비워줘" in text or "큐 비워줘" in text:
        return ["--mode", "job-clear"]

    if "러닝 작업 리셋" in text or "running 작업 리셋" in text.lower():
        return ["--mode", "job-reset-running"]

    # 실패 재시도
    if any(word in text for word in ["실패한 것만 다시 만들어줘", "실패 재시도", "실패한 번호 다시", "실패한것만", "실패만 다시"]):
        return ["--mode", "retry-failed"]

    # 인기 쇼츠 분석
    # 예: 강아지 쇼츠 분석해줘 / 쇼츠 분석 강아지 / 인기 쇼츠 분석 강아지
    if "쇼츠" in text and "분석" in text:
        query = text
        query = re.sub(r"인기\s*쇼츠\s*분석", "", query)
        query = re.sub(r"쇼츠\s*분석", "", query)
        query = re.sub(r"분석해줘|분석", "", query)
        query = re.sub(r"해줘|해봐|좀", "", query).strip()
        if not query:
            query = "한국 쇼츠 인기"
        return ["--mode", "analyze-shorts", "--query", query, "--limit", "10"]

    # N번 상세보기 / 자세히
    m = re.search(r"(\d+)\s*번\s*(상세보기|상세|자세히|디테일)", text)
    if m:
        return ["--mode", "detail", "--detail-index", m.group(1)]

    # N번 소스검사 / 리소스검사 / preflight
    m = re.search(r"(\d+)\s*번\s*(소스검사|리소스검사|프리플라이트|preflight|자료검사)", text, re.IGNORECASE)
    if m:
        return ["--mode", "preflight", "--detail-index", m.group(1)]

    # N번 분석/검수/전략
    numbered_modes = [
        (r"수익성\s*분석", "monetization"),
        (r"승률\s*분석", "predict"),
        (r"PD\s*검수|pd\s*검수", "pd-review"),
        (r"패키징\s*추천", "packaging"),
        (r"수익화\s*전략", "revenue-plan"),
    ]
    for pattern, mode in numbered_modes:
        m = re.search(rf"(\d+)\s*번\s*({pattern})", text, re.IGNORECASE)
        if m:
            return ["--mode", mode, "--detail-index", m.group(1)]

    # Scene 테스트 (--mode scene-test, --select)
    m = re.search(r"(\d+)\s*번\s*장면\s*테스트", text)
    if m:
        return ["--mode", "scene-test", "--select", m.group(1)]
    m = re.search(r"(\d+)\s*번\s*씬\s*테스트", text, re.IGNORECASE)
    if m:
        return ["--mode", "scene-test", "--select", m.group(1)]
    m = re.search(r"(\d+)\s*번\s*편집\s*플랜\s*테스트", text)
    if m:
        return ["--mode", "scene-test", "--select", m.group(1)]
    m = re.search(r"(?i)scene\s*테스트\s*(\d+)\s*번", text)
    if m:
        return ["--mode", "scene-test", "--select", m.group(1)]
    m = re.search(r"(?i)scene\s*테스트\s*(\d+)", text)
    if m:
        return ["--mode", "scene-test", "--select", m.group(1)]

    # B-roll 현황 / 요약
    tl = text.lower()
    if re.search(r"(?i)broll\s+summary", text) or any(
        phrase in text
        for phrase in ("B-roll 현황", "B-roll 상태", "브롤 현황", "브롤 요약", "브롤 상태")
    ):
        if re.search(r"(?i)b\s*-\s*roll|broll|브롤", text) or "summary" in tl:
            return ["--mode", "broll-summary"]

    # B-roll 재태깅
    if any(
        phrase in text
        for phrase in ("B-roll 재태깅", "브롤 재태깅", "브롤 다시 분석")
    ) or re.search(r"(?i)broll\s*[-_]?\s*retag|broll-retag", text):
        if re.search(r"(?i)b\s*-\s*roll|broll|브롤|retag", text):
            return ["--mode", "broll-retag"]

    has_broll_word = bool(re.search(r"(?i)b\s*-\s*roll|broll|브롤", text))

    # B-roll 수집 (collect-broll)
    if re.search(r"(?:B-roll|broll|브롤)\s*점검", text, re.I):
        nums = re.findall(r"\d+", text)
        out: list[str] = []
        for n in nums:
            k = int(n)
            if 1 <= k <= 99:
                s = str(k)
                if s not in out:
                    out.append(s)
        if out:
            return ["--mode", "broll-precheck", "--select", ",".join(out)]

    if has_broll_word and "수집" in text:
        cleaned = text
        cleaned = re.sub(r"(?i)b\s*-\s*roll|broll|브롤", " ", cleaned)
        cleaned = re.sub(r"수집", " ", cleaned)
        cleaned = re.sub(r"(?i)해줘|해봐|좀|해\s*줘|주세요|please", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        parts = [p for p in re.split(r"[\s,]+", cleaned) if p]
        argv = ["--mode", "collect-broll"]
        if parts:
            argv.extend(["--keyword", " ".join(parts)])
        return argv

    # B-roll 선택 테스트 (broll-pick-test)
    if re.search(r"(?i)broll[-_]pick[-_]test", text):
        rest = re.split(r"(?i)broll[-_]pick[-_]test", text, maxsplit=1)[1]
        tokens = [t for t in re.split(r"[\s,]+", rest.strip()) if t]
        emotion = None
        keyword = None
        for t in tokens:
            tlow = t.lower()
            if tlow in TODAYDDM_BROLL_EMOTIONS:
                if emotion is None:
                    emotion = tlow
                elif keyword is None:
                    keyword = t
            elif keyword is None:
                keyword = t
        argv = ["--mode", "broll-pick-test"]
        if emotion:
            argv.extend(["--emotion", emotion])
        if keyword:
            argv.extend(["--keyword", keyword])
        return argv

    is_scene_word = bool(re.search(r"(?i)scene\s*테스트|장면|편집\s*플랜|(?<!\w)씬(?!\w)", text))
    if (
        has_broll_word
        and "테스트" in text
        and "수집" not in text
        and not is_scene_word
    ):
        tokens = re.findall(r"[A-Za-z가-힣]{2,}", text)
        stop = {
            "브롤", "broll", "roll", "테스트", "선택", "해줘", "해봐", "좀",
            "해", "주세요", "b", "pick", "test",
        }
        emotion = None
        keyword = None
        for t in tokens:
            tlow = t.lower()
            if tlow in stop:
                continue
            if tlow in TODAYDDM_BROLL_EMOTIONS:
                if emotion is None:
                    emotion = tlow
                continue
            if keyword is None:
                keyword = t
        argv = ["--mode", "broll-pick-test"]
        if emotion:
            argv.extend(["--emotion", emotion])
        if keyword:
            argv.extend(["--keyword", keyword])
        return argv

    # N번 만들어줘 → Telegram 봇에서 B-roll 사전 점검 후 처리 (여기서는 CLI 매핑 안 함)
    return None


try:
    from telegram_natural_commands import match_todayddm_cli_argv as _nc_match_argv
except Exception:
    _nc_match_argv = None


def match_todayddm_cli_argv(user_message: str):
    if _nc_match_argv:
        argv = _nc_match_argv(user_message)
        if argv:
            return argv
    return _fallback_match_todayddm_cli_argv(user_message)


def clip_telegram(text: str, limit: int = 3500) -> str:
    return trim_message(text, limit=limit)


def run_todayddm_cli_argv(argv: list[str], timeout: int = 60 * 60) -> str:
    cli = TODAYDDM_DIR_PATH / TODAYDDM_CLI
    cmd = [TODAYDDM_PYTHON, str(cli), *[str(x) for x in argv]]
    result = subprocess.run(
        cmd,
        cwd=str(TODAYDDM_DIR_PATH),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    output = ""
    if result.stdout:
        output += result.stdout
    if result.stderr:
        output += "\n[오류/경고]\n" + result.stderr
    if result.returncode != 0 and not output.strip():
        output = f"CLI exit code {result.returncode}"
    return output.strip()


def extract_make_selection_from_argv(argv: list[str]) -> str:
    if not argv:
        return ""
    try:
        if "--mode" in argv:
            mode_idx = argv.index("--mode")
            mode = argv[mode_idx + 1] if mode_idx + 1 < len(argv) else ""
            if mode not in ["make", "make-queue"]:
                return ""
        if "--select" in argv:
            sel_idx = argv.index("--select")
            selection = argv[sel_idx + 1] if sel_idx + 1 < len(argv) else ""
            return re.sub(r"[^0-9,]", "", selection)
    except Exception:
        return ""
    return ""


_READONLY_CLI_MODES = frozenset(
    {
        "candidates",
        "detail",
        "job-queue",
        "recent-videos",
        "db-summary",
        "channel-plan",
        "predict",
        "pd-review",
        "packaging",
        "monetization",
        "revenue-plan",
        "preflight",
        "analyze-shorts",
        "followups",
        "candidate-clusters",
        "broll-summary",
        "scene-test",
        "broll-pick-test",
        "channel-profile",
        "switch-profile",
    }
)


def _readonly_cli_mode_from_argv(argv: List[str]) -> str:
    try:
        i = argv.index("--mode")
        return str(argv[i + 1]).strip()
    except (ValueError, IndexError):
        return ""


def _is_readonly_cli_argv(argv: List[str]) -> bool:
    m = _readonly_cli_mode_from_argv(argv)
    return bool(m) and m in _READONLY_CLI_MODES


async def handle_todayddm_cli_natural_command(
    update: Update, user_message: str, context: Optional[ContextTypes.DEFAULT_TYPE] = None
) -> bool:
    """
    신규 TodayDDM CLI 명령 처리.
    처리한 경우 True, 아니면 False.
    make-queue 계열은 B-roll 사전 점검 후 버튼으로 진행한다.
    """
    global TODAYDDM_WAITING_SELECTION

    pc_sel = parse_broll_precheck_selection_message(user_message)
    if pc_sel:
        await update.message.reply_text(f"🔎 후보 {pc_sel} — B-roll 사전 점검 실행 중…")
        try:
            output = run_todayddm_cli_argv(
                ["--mode", "broll-precheck", "--select", pc_sel],
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            await update.message.reply_text("⏱️ B-roll 점검(300초) 시간이 초과됐습니다.")
            return True
        except Exception as exc:
            await update.message.reply_text(f"❌ B-roll 점검 실패\n\n{exc}")
            return True
        for part in split_long_message(output, limit=3500):
            await update.message.reply_text(part)
        return True

    make_sel = parse_make_selection_message(user_message)
    if make_sel:
        data = None
        err_note = ""
        try:
            raw = run_todayddm_cli_argv(
                ["--mode", "broll-precheck", "--select", make_sel, "--json"],
                timeout=300,
            )
            data = _parse_json_object_from_cli_stdout(raw)
        except subprocess.TimeoutExpired:
            err_note = "⏱️ B-roll 사전 점검(300초)이 초과되어, 기존 방식(큐 확인)으로 진행합니다.\n\n"
            data = None
        except Exception as exc:
            err_note = f"⚠️ B-roll 사전 점검 실패: {exc}\n기존 방식(큐 확인)으로 진행합니다.\n\n"
            data = None

        if data is None:
            keyboard = [
                [InlineKeyboardButton("✅ 큐에 넣기", callback_data=f"queue_confirm:{make_sel}")],
                [InlineKeyboardButton("❌ 취소", callback_data="make_cancel")],
            ]
            await update.message.reply_text(
                err_note + f"{make_sel.replace(',', ', ')}번 영상을 작업 큐에 넣을까요?",
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
            TODAYDDM_WAITING_SELECTION = True
            return True

        miss = list(data.get("missing_keywords") or [])
        kws = list(data.get("recommended_keywords") or [])
        ac = data.get("available_counts") or {}
        title = str(data.get("title") or "")[:200]
        emotions = ", ".join(data.get("emotions") or [])
        sel_disp = make_sel.replace(",", ", ")

        lines = [
            f"🎞️ {sel_disp}번 후보 B-roll 사전 점검",
            "",
            f"제목 요약: {title}" if title else "",
            f"예상 감정: {emotions}" if emotions else "",
            f"필요 키워드: {', '.join(kws) if kws else '(추론 없음)'}",
            "",
            "현재 보유:",
        ]
        lines = [x for x in lines if x != ""]
        for kw in kws:
            lines.append(f"  • {kw}: {int(ac.get(kw, 0))}개")
        lines.append("")
        if miss:
            lines.append(f"부족: {', '.join(miss)}")
        else:
            lines.append("부족: 없음")
        lines.append("")
        lines.append("제작 전에 부족한 B-roll을 수집할까요?")

        keyboard = [
            [
                InlineKeyboardButton("✅ 수집 후 제작", callback_data=f"broll_collect_make:{make_sel}"),
                InlineKeyboardButton("⏭️ 그냥 제작", callback_data=f"broll_skip_make:{make_sel}"),
            ],
            [InlineKeyboardButton("❌ 취소", callback_data="make_cancel")],
        ]
        await update.message.reply_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        TODAYDDM_WAITING_SELECTION = True
        return True

    argv = match_todayddm_cli_argv(user_message)
    if not argv:
        return False

    selection = extract_make_selection_from_argv(argv)
    if selection:
        mode = ""
        if "--mode" in argv:
            try:
                mode = argv[argv.index("--mode") + 1]
            except Exception:
                mode = ""
        confirm_callback = "queue_confirm" if mode == "make-queue" else "make_confirm"
        confirm_text = "작업 큐에 넣을까요?" if mode == "make-queue" else "실제로 제작할까요?"
        keyboard = [
            [
                InlineKeyboardButton(
                    "✅ 큐에 넣기" if mode == "make-queue" else "✅ 제작 시작",
                    callback_data=f"{confirm_callback}:{selection}",
                )
            ],
            [InlineKeyboardButton("❌ 취소", callback_data="make_cancel")],
        ]
        prompt_text = (
            f"{selection}번 영상을 작업 큐에 넣을까요?"
            if mode == "make-queue"
            else f"{selection}번 영상 제작으로 이해했습니다.\n{confirm_text}"
        )
        await update.message.reply_text(
            prompt_text,
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        TODAYDDM_WAITING_SELECTION = True
        return True

    mode_name = "TodayDDM 명령"
    mode_val = ""
    if "--mode" in argv:
        try:
            mode_val = argv[argv.index("--mode") + 1]
            mode_name = mode_val
        except Exception:
            pass

    chat_id = update.effective_chat.id
    is_readonly = _is_readonly_cli_argv(argv)

    if is_readonly and context is not None and _stale_text_route_skip(context, chat_id):
        print("[STALE] skip todayddm natural before busy_message", flush=True)
        return True

    await update.message.reply_text(f"🔎 TodayDDM `{mode_name}` 실행 중입니다.", parse_mode=None)

    if is_readonly and context is not None and _stale_text_route_skip(context, chat_id):
        print("[STALE] skip todayddm natural before cli", flush=True)
        return True

    if mode_val in ("broll-summary", "scene-test", "broll-pick-test", "broll-precheck"):
        timeout = 300
    else:
        timeout = 60 * 60

    long_modes = {"collect", "broll-retag", "retry-failed", "job-retry-failed"}
    acquired_long = False
    if mode_val in long_modes:
        acquired_long = _acquire_long_task_lock("generic")
        if not acquired_long:
            await update.message.reply_text("⚠️ 현재 긴 작업이 실행 중입니다. 완료 후 다시 시도하세요.")
            return True

    try:
        output = run_todayddm_cli_argv(argv, timeout=timeout)
    except subprocess.TimeoutExpired:
        if is_readonly and context is not None and _stale_text_route_skip(context, chat_id):
            return True
        await update.message.reply_text("⏱️ TodayDDM CLI 실행 시간이 초과됐습니다.")
        return True
    except Exception as exc:
        if is_readonly and context is not None and _stale_text_route_skip(context, chat_id):
            return True
        await update.message.reply_text(f"❌ TodayDDM CLI 실행 실패\n\n{exc}")
        return True
    finally:
        if acquired_long:
            _release_long_task_lock("generic")

    for part in split_long_message(output, limit=3500):
        if is_readonly and context is not None and _stale_text_route_skip(context, chat_id):
            print(
                f"[STALE] stop sending split todayddm mode={mode_val} "
                f"request_id={context.user_data.get(TEXT_ROUTE_REQUEST_ID_KEY)}",
                flush=True,
            )
            return True
        await update.message.reply_text(part)

    return True


# =========================================================
# AI / 상태
# =========================================================

def build_korean_prompt(user_message: str) -> str:
    return (
        "반드시 한국어로만 답변해줘. "
        "전문용어는 쉽게 풀어서 설명해줘. "
        "답변은 핵심 위주로 해줘. "
        "사용자가 다음에 무엇을 해야 하는지도 알려줘. "
        f"사용자 요청: {user_message}"
    )


def ask_openai_api_text(user_message: str, timeout: int = 120) -> str:
    """
    일반 대화/코드 질문용 OpenAI API 직접 호출 함수.
    OpenClaw를 거치지 않는다.
    반드시 한국어로 답변한다.
    쉬운 설명 + 다음 행동 제안을 포함한다.
    """
    if OpenAI is None:
        return (
            "OpenAI API 설정 오류: `openai` 패키지가 설치되어 있지 않습니다.\n\n"
            "봇 venv에서 다음을 실행하세요.\n"
            "  pip install openai"
        )
    key = (os.getenv("OPENAI_API_KEY") or "").strip()
    if not key:
        return (
            "OPENAI_API_KEY가 .env에 없습니다.\n\n"
            "일반 대화를 OpenAI API로 받으려면 키를 설정하세요."
        )
    model = OPENAI_MODEL or "gpt-4.1-mini"
    system = (
        "당신은 도움이 되는 어시스턴트입니다. "
        "반드시 한국어로만 답변하세요. "
        "전문 용어는 비전문가도 이해할 수 있게 풀어서 설명하세요. "
        "답변 끝에 사용자가 취할 수 있는 다음 행동(1~3가지)을 짧게 제안하세요."
    )
    user_block = build_korean_prompt(user_message)
    try:
        client = OpenAI(api_key=key, timeout=float(timeout))
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_block},
            ],
            temperature=0.4,
        )
        choice = resp.choices[0].message
        text = (getattr(choice, "content", None) or "").strip()
        if not text:
            return "OpenAI API 호출 실패: 모델이 빈 응답을 반환했습니다."
        return text
    except Exception as exc:
        return f"OpenAI API 호출 실패: {exc}"


async def get_chatgpt_page():
    global CHATGPT_PLAYWRIGHT
    global CHATGPT_CONTEXT
    global CHATGPT_PAGE

    if async_playwright is None:
        raise RuntimeError(
            "Playwright가 설치되어 있지 않습니다.\n\n"
            "아래 명령을 실행하세요.\n"
            "pip install playwright\n"
            "python -m playwright install chromium"
        )

    if CHATGPT_PAGE is not None:
        try:
            if not CHATGPT_PAGE.is_closed():
                return CHATGPT_PAGE
        except Exception:
            pass

    profile_dir = _telegram_bot_repo_path(CHATGPT_PROFILE_DIR)
    profile_dir.mkdir(parents=True, exist_ok=True)

    CHATGPT_PLAYWRIGHT = await async_playwright().start()

    launch_kwargs = {
        "headless": CHATGPT_HEADLESS,
        "viewport": {"width": 1400, "height": 1000},
        "accept_downloads": False,
    }

    if CHATGPT_BROWSER_CHANNEL:
        launch_kwargs["channel"] = CHATGPT_BROWSER_CHANNEL

    CHATGPT_CONTEXT = await CHATGPT_PLAYWRIGHT.chromium.launch_persistent_context(
        user_data_dir=str(profile_dir),
        **launch_kwargs,
    )

    pages = CHATGPT_CONTEXT.pages
    CHATGPT_PAGE = pages[0] if pages else await CHATGPT_CONTEXT.new_page()
    CHATGPT_PAGE.set_default_timeout(CHATGPT_TIMEOUT_SEC * 1000)

    await CHATGPT_PAGE.goto(CHATGPT_URL, wait_until="domcontentloaded")
    return CHATGPT_PAGE


async def ask_chatgpt_web(user_message: str) -> str:
    prompt = build_korean_prompt(user_message)

    async with CHATGPT_WEB_LOCK:
        try:
            page = await get_chatgpt_page()
            await page.bring_to_front()

            body_text = ""
            try:
                body_text = await page.locator("body").inner_text(timeout=10000)
            except Exception:
                body_text = ""

            security_words = [
                "사람인지 확인하십시오",
                "사람인지 확인",
                "Verify you are human",
                "Checking your browser",
                "잠시만 기다리십시오",
                "Cloudflare",
            ]

            if any(word in body_text for word in security_words):
                return (
                    "현재 ChatGPT 창이 사람 인증/Cloudflare 화면에 멈춰 있습니다.\n\n"
                    "열려 있는 Chrome 창에서 체크박스를 직접 누르고 ChatGPT 입력창이 보일 때까지 기다린 뒤, "
                    "텔레그램에서 다시 메시지를 보내세요.\n\n"
                    "이 코드는 인증 우회를 하지 않고, 통과된 브라우저 프로필만 재사용합니다."
                )

            if (
                "Log in" in body_text
                or "Sign up" in body_text
                or "로그인" in body_text
                or "가입" in body_text
            ):
                return (
                    "ChatGPT 로그인이 필요합니다.\n\n"
                    "열려 있는 Chrome 창에서 직접 로그인하세요.\n"
                    "로그인 후 ChatGPT 입력창이 보이면 텔레그램에서 다시 메시지를 보내세요."
                )

            input_selectors = [
                "#prompt-textarea",
                "[data-testid='prompt-textarea']",
                "div[contenteditable='true']",
                "textarea",
                "p[data-placeholder]",
            ]

            input_box = None
            for selector in input_selectors:
                locator = page.locator(selector).last
                try:
                    await locator.wait_for(state="visible", timeout=8000)
                    input_box = locator
                    break
                except Exception:
                    continue

            if input_box is None:
                return (
                    "ChatGPT 입력창을 찾지 못했습니다.\n\n"
                    "열려 있는 Chrome 창에서 다음을 확인하세요.\n"
                    "1) ChatGPT 메인 화면까지 들어갔는지\n"
                    "2) 사람 인증/로그인 화면이 아닌지\n"
                    "3) 입력창이 실제로 보이는지\n\n"
                    "입력창이 보이면 텔레그램에서 다시 메시지를 보내세요."
                )

            before_count = await page.locator("[data-message-author-role='assistant']").count()

            await input_box.click()

            try:
                await page.keyboard.press("Control+A")
                await page.keyboard.press("Backspace")
            except Exception:
                pass

            tag_name = await input_box.evaluate("el => el.tagName.toLowerCase()")
            if tag_name == "textarea":
                await input_box.fill(prompt)
                await input_box.press("Enter")
            else:
                await page.keyboard.insert_text(prompt)
                await page.keyboard.press("Enter")

            start_time = time.time()
            last_answer = ""
            stable_count = 0

            while time.time() - start_time < CHATGPT_TIMEOUT_SEC:
                messages = page.locator("[data-message-author-role='assistant']")
                count = await messages.count()

                if count > before_count:
                    answer = (await messages.nth(count - 1).inner_text()).strip()

                    if answer and answer == last_answer:
                        stable_count += 1
                    else:
                        stable_count = 0
                        last_answer = answer

                    if answer and stable_count >= 3:
                        return answer

                await asyncio.sleep(2)

            if last_answer:
                return last_answer + "\n\n[참고] 제한 시간 때문에 답변 완료 여부는 확실하지 않습니다."

            return "ChatGPT 웹에서 제한 시간 안에 답변을 가져오지 못했습니다."

        except PlaywrightTimeoutError:
            return "ChatGPT 웹 응답 시간이 초과되었습니다. 열린 Chrome 창의 상태를 확인하세요."
        except Exception as exc:
            return f"ChatGPT 웹 연결 중 오류가 발생했습니다.\n\n{exc}"


async def ask_ai_text(user_message: str) -> str:
    if AI_PROVIDER == "openai":
        return await asyncio.to_thread(ask_openai_api_text, user_message, 120)

    if AI_PROVIDER == "chatgpt_web":
        return await ask_chatgpt_web(user_message)

    if AI_PROVIDER == "auto":
        api_ans = await asyncio.to_thread(ask_openai_api_text, user_message, 120)
        openai_fail_markers = (
            "OPENAI_API_KEY",
            "OpenAI API 호출 실패",
            "OpenAI API 설정 오류",
        )
        if not any(m in api_ans for m in openai_fail_markers):
            return api_ans

        web_answer = await ask_chatgpt_web(user_message)
        web_fail_signals = [
            "Playwright가 설치되어 있지 않습니다",
            "로그인 세션 파일이 없습니다",
            "로그인 세션이 만료",
            "입력창을 찾지 못했습니다",
            "응답 시간이 초과",
            "연결 중 오류",
            "답변을 가져오지 못했습니다",
        ]
        if not any(signal in web_answer for signal in web_fail_signals):
            return (
                "⚠️ OpenAI API를 사용할 수 없어 ChatGPT 웹으로 답변합니다.\n\n"
                f"[OpenAI 쪽 안내]\n{trim_message(api_ans, 1000)}\n\n"
                f"{web_answer}"
            )

        return (
            "⚠️ OpenAI API와 ChatGPT 웹 모두 사용할 수 없습니다.\n\n"
            f"[OpenAI]\n{trim_message(api_ans, 800)}\n\n"
            f"[웹]\n{trim_message(web_answer, 800)}"
        )

    return await asyncio.to_thread(ask_openai_api_text, user_message, 120)


def summarize_todayddm_status() -> str:
    text = "📡 TodayDDM 상태 요약\n\n"
    status = get_todayddm_status()
    text += trim_message(status, 2000)
    text += "\n\nTodayDDM 자연어 명령 예시:\n"
    text += "오늘 트렌드 수집해줘\n"
    text += "후보 다시 보여줘\n"
    text += "1번 상세보기\n"
    text += "1,3번 만들어줘\n"
    text += "작업 큐 보여줘\n"
    text += "현재 상태 어때?\n"
    return text


# =========================================================
# TodayDDM 자동화 관련
# =========================================================

def run_todayddm_collect() -> str:
    return run_todayddm_cli_argv(["--mode", "collect"], timeout=60 * 60)


def run_todayddm_collect_all() -> str:
    """점수 임계 미달 후보도 점수와 함께 표시. 매일 아침 자동 수집용."""
    return run_todayddm_cli_argv(["--mode", "collect-all"], timeout=60 * 60)


def _format_candidates_friendly() -> str:
    """state/todayddm_candidates.json에서 직접 후보를 읽어 사용자 친화 포맷으로 변환.
    종합/소스/수익/위험 같은 코드 형식 대신 이모지 + 한국어 라벨로 한눈에 알아보게 한다.
    """
    import json as _json
    from pathlib import Path as _Path
    paths = [
        _Path("state/todayddm_candidates.json"),
        _Path("state/latest_candidates.json"),
    ]
    data = None
    for p in paths:
        if p.exists():
            try:
                data = _json.loads(p.read_text(encoding="utf-8"))
                break
            except Exception:
                continue
    if not data:
        return "(후보 데이터 파일을 읽지 못했습니다)"
    cands = data.get("candidates") or data.get("topic_candidates") or []
    if not cands:
        return "(후보가 0개입니다)"

    risk_emoji = {"low": "🟢", "medium": "🟡", "high": "🔴"}
    risk_kr = {"low": "낮음", "medium": "보통", "high": "높음"}
    lines = [f"🔥 오늘 트렌드 후보 {len(cands)}개", ""]
    for i, c in enumerate(cands, 1):
        topic = (c.get("topic") or c.get("title") or "?").strip()
        hook = (c.get("hook") or "").strip()
        score = int(c.get("total_score", 0) or 0)
        risk = str(c.get("risk_level", "")).lower().strip()
        pf = c.get("asset_preflight") or {}
        ar = int(pf.get("asset_ready_score", 0) or 0)
        if ar >= 75:
            asset_label = "✅ 자료 풍부"
        elif ar >= 50:
            asset_label = "⚠️ 자료 보통"
        else:
            asset_label = "❌ 자료 부족"
        risk_label = f"{risk_emoji.get(risk, '⚪')} 위험 {risk_kr.get(risk, '?')}"
        lines.append(f"{i}. {topic}")
        if hook and hook != topic:
            lines.append(f"   훅: {hook}")
        lines.append(f"   ⭐ {score}점  {asset_label}  {risk_label}")
        lines.append("")
    lines.append("만들 번호를 입력하세요. 예: 1,3,7")
    return "\n".join(lines).strip()


def _clean_collect_output(out: str) -> str:
    """collect / collect-all stdout에서 후보 목록 부분만 추출. yt-dlp·pipeline·openai
    같은 진행 로그를 제거해서 매일 아침 메시지를 깔끔하게 만든다.

    print_candidates_for_telegram의 첫 줄(`✅ 오늘 트렌드 후보 수집 완료`)을 marker로 사용.
    찾으면 그 이후만, 못 찾으면 알려진 로그 prefix 라인을 필터링 fallback.
    """
    if not out:
        return ""
    marker = "✅ 오늘 트렌드 후보 수집 완료"
    idx = out.find(marker)
    if idx >= 0:
        return out[idx:].strip()
    # fallback: 알려진 진행 로그 prefix 제거
    _LOG_PREFIXES = (
        "[yt-dlp", "[pipeline", "[openai", "[heartbeat", "[broll", "[assets",
        "[config", "[render", "[scene-detect", "[ffmpeg", "[telegram",
        "🤖 [", "🔥 [", "🧠 [", "♻️ [", "✅ Pexels",
    )
    cleaned = []
    for line in out.split("\n"):
        s = line.strip()
        if any(s.startswith(p) for p in _LOG_PREFIXES):
            continue
        cleaned.append(line)
    return "\n".join(cleaned).strip()


def run_todayddm_make(selection: str) -> str:
    safe_selection = re.sub(r"[^0-9,]", "", selection)
    if not safe_selection:
        return "선택 번호가 없습니다. 예: 1,3,7"
    return run_todayddm_cli_argv(["--mode", "make-queue", "--select", safe_selection], timeout=60)


def stop_all_todayddm_processes() -> str:
    command = r"""
mkdir -p ${TODAYDDM_DIR}/state

echo '======================================'
echo '🛑 TodayDDM 전체 작업 종료 시작'
echo '======================================'

echo ''
echo '[종료 전 프로세스]'
ps -ef | grep -E 'todayddm_cli.py|todayddm_make.sh|yt-dlp|ffmpeg|whisper' | grep -v grep || true

echo ''
echo '[종료 명령 실행]'
pkill -f todayddm_cli.py || true
pkill -f todayddm_make.sh || true
pkill -f yt-dlp || true
pkill -f ffmpeg || true
pkill -f whisper || true

sleep 1

echo '⏹️ 현재 작업 없음' > ${TODAYDDM_DIR}/state/current_status.txt

echo ''
echo '[종료 후 남아있는 프로세스]'
ps -ef | grep -E 'todayddm_cli.py|todayddm_make.sh|yt-dlp|ffmpeg|whisper' | grep -v grep || true

echo ''
echo '[작업 큐 running 정리]'
if cd ${TODAYDDM_DIR} 2>/dev/null; then
  if [ -f ./venv311/bin/python ]; then
    ./venv311/bin/python todayddm_cli.py --mode job-reset-running || true
  elif [ -f ./venv/bin/python ]; then
    ./venv/bin/python todayddm_cli.py --mode job-reset-running || true
  else
    python3 todayddm_cli.py --mode job-reset-running || true
  fi
else
  echo 'todayddm 경로 없음 — job-reset-running 생략'
fi

echo ''
echo '======================================'
echo '🛑 TodayDDM 전체 작업 종료 완료'
echo '(프로세스 종료 후 job-reset-running 으로 큐의 running 을 failed 로 정리했습니다.)'
echo '======================================'
"""
    output = run_wsl(command, timeout=30)
    return output or "🛑 TodayDDM 전체 작업 종료 완료"


def find_latest_todayddm_video() -> str:
    return run_wsl(
        r"""
find ${TODAYDDM_DIR}/todayddm_export \
     ${TODAYDDM_DIR}/todayddm_output \
  -type f -name '*.mp4' \
  ! -name '*.tmp.mp4' \
  ! -name '*tmp*' \
  ! -name '*.part' \
  ! -name '*.temp-audio.m4a' \
  ! -path '*todayddm_resources*' \
  ! -path '*assets_*' \
  -size +3M \
  -printf '%T@ %p\n' \
| sort -nr \
| while read -r _ path; do
    DURATION=$(ffprobe -v error -show_entries format=duration \
      -of default=noprint_wrappers=1:nokey=1 "$path" 2>/dev/null || true)

    if [ -z "$DURATION" ]; then
      continue
    fi

    OK=$(awk -v d="$DURATION" 'BEGIN { if (d >= 3) print "1"; else print "0" }')
    if [ "$OK" = "1" ]; then
      echo "$path"
      break
    fi
  done
""",
        timeout=60,
    ).strip()


def get_todayddm_status() -> str:
    return run_wsl(
        "cat ${TODAYDDM_DIR}/state/current_status.txt 2>/dev/null || echo '아직 진행 상태 파일이 없습니다.'",
        timeout=30,
    )


def get_latest_video_path() -> str:
    return find_latest_todayddm_video()


def get_valid_video_paths_since(epoch: float) -> list[str]:
    safe_epoch = str(float(epoch or 0))
    command = rf"""
find ${TODAYDDM_DIR}/todayddm_export \
     ${TODAYDDM_DIR}/todayddm_output \
  -type f -name '*.mp4' \
  ! -name '*.tmp.mp4' \
  ! -name '*tmp*' \
  ! -name '*.part' \
  ! -name '*.temp-audio.m4a' \
  ! -path '*todayddm_resources*' \
  ! -path '*assets_*' \
  -size +3M \
  -printf '%T@ %p\n' \
| awk -v start='{safe_epoch}' '$1 >= start {{print}}' \
| sort -n \
| while read -r ts path; do
    DURATION=$(ffprobe -v error -show_entries format=duration \
      -of default=noprint_wrappers=1:nokey=1 "$path" 2>/dev/null || true)

    if [ -z "$DURATION" ]; then
      continue
    fi

    OK=$(awk -v d="$DURATION" 'BEGIN {{ if (d >= 3) print "1"; else print "0" }}')
    if [ "$OK" = "1" ]; then
      echo "$path"
    fi
  done
"""
    output = run_wsl(command, timeout=60).strip()
    if not output:
        return []
    return [line.strip() for line in output.splitlines() if line.strip()]


def job_queue_has_pending_or_running() -> bool:
    """
    job-queue CLI 출력에 [queued] / [running] 행이 있으면 True.
    조회 실패 시 False 종료로 인한 오동작을 막기 위해 True(바쁨)로 본다.
    """
    try:
        txt = run_todayddm_cli_argv(["--mode", "job-queue"], timeout=60)
    except Exception:
        return True
    return bool(re.search(r"\[(queued|running)\]", txt or "", re.I))


def is_todayddm_process_running() -> bool:
    output = run_wsl(
        "ps -ef | grep -E 'todayddm_cli.py|todayddm_make.sh|ffmpeg' | grep -v grep || true",
        timeout=15,
    )
    return bool(output.strip())


def get_todayddm_latest_log_tail(lines: int = 80) -> str:
    safe_lines = max(20, min(int(lines), 300))
    return run_wsl(
        "LATEST=$(ls -t ${TODAYDDM_DIR}/logs/make_*.log 2>/dev/null | head -n 1); "
        f"if [ -n \"$LATEST\" ]; then echo \"로그 파일: $LATEST\"; tail -n {safe_lines} \"$LATEST\"; "
        "else echo 'make 로그 파일이 없습니다.'; fi",
        timeout=30,
    )


def _safe_run_todayddm_mode(mode: str, timeout: int = 300) -> str:
    return run_todayddm_cli_argv(["--mode", mode], timeout=timeout)


def _latest_quality_report_path() -> str:
    return run_wsl(
        r"""
cd ${TODAYDDM_DIR} || exit 0
python3 - <<'PY'
from pathlib import Path
paths=[]
for d in ["todayddm_output","todayddm_export","logs","todayddm_resources/run_history"]:
    p=Path(d)
    if not p.exists():
        continue
    for x in p.rglob("*quality_report*.json"):
        if x.is_file():
            paths.append(x)
if not paths:
    print("")
else:
    paths.sort(key=lambda x: x.stat().st_mtime, reverse=True)
    print(str(paths[0]))
PY
""",
        timeout=60,
    ).strip()


def get_latest_quality_report_summary() -> str:
    out = run_wsl(
        r"""
cd ${TODAYDDM_DIR} || exit 0
python3 - <<'PY'
import json
from pathlib import Path
paths=[]
for d in ["todayddm_output","todayddm_export","logs","todayddm_resources/run_history"]:
    p=Path(d)
    if not p.exists():
        continue
    for x in p.rglob("*quality_report*.json"):
        if x.is_file():
            paths.append(x)
if not paths:
    print("최근 quality_report.json을 찾지 못했습니다.")
    raise SystemExit(0)
paths.sort(key=lambda x: x.stat().st_mtime, reverse=True)
p = paths[0]
try:
    data = json.loads(p.read_text(encoding="utf-8"))
except Exception as exc:
    print(f"리포트 파싱 실패: {p} / {exc}")
    raise SystemExit(0)
w = data.get("warnings") or []
e = data.get("errors") or []
print("🏆 최근 품질 리포트")
print(f"파일: {p}")
print(f"등급: {data.get('quality_grade','-')}")
print(f"상태: {data.get('overall_status','-')}")
print(f"길이: {data.get('duration_sec','-')}초 / 오디오: {data.get('audio_duration_sec','-')}초")
print(f"해상도: {data.get('width','-')}x{data.get('height','-')}")
print(f"quality_score: {data.get('quality_score','-')}")
print(f"hook_quality: {data.get('hook_quality','-')}")
print(f"retention_risk: {data.get('retention_risk','-')}")
print(f"estimated_retention: {data.get('estimated_retention','-')}")
print(f"estimated_watchtime: {data.get('estimated_watchtime','-')}")
print(f"scene_count: {data.get('scene_count','-')}")
print(f"beat_count: {data.get('beat_count','-')}")
print(f"cta_exists: {data.get('cta_exists','-')}")
if w:
    print("경고:")
    for it in w[:8]:
        print(f"- {it}")
if e:
    print("에러:")
    for it in e[:8]:
        print(f"- {it}")
PY
""",
        timeout=60,
    )
    return out.strip() or "최근 quality_report를 찾지 못했습니다."


def get_recent_failure_log_summary(lines: int = 120) -> str:
    n = max(60, min(int(lines), 400))
    return run_wsl(
        f"""
cd ${TODAYDDM_DIR} || exit 0
LATEST=$(ls -t logs/*.log 2>/dev/null | head -n 1)
if [ -z "$LATEST" ]; then
  echo "⚠️ 최근 실패 로그가 없습니다."
  exit 0
fi
echo "⚠️ 최근 실패 로그 요약"
echo "로그 파일: $LATEST"
echo ""
echo "핵심 에러:"
tail -n {n} "$LATEST" | grep -E -i 'FAIL|ERROR|Traceback|Exception|ffmpeg|moviepy|TTS|broll|validate_rendered|ffprobe|렌더링 결과|용량 비정상|scene|asset|edge_tts|moov|손상' | tail -n 40 || echo "(핵심 에러 키워드 없음)"
""",
        timeout=60,
    ).strip()


def get_latest_scene_plan_summary() -> str:
    return run_wsl(
        r"""
cd ${TODAYDDM_DIR} || exit 0
python3 - <<'PY'
import json
from pathlib import Path
p = Path("todayddm_resources/run_history/scene_plan.json")
if not p.exists():
    print("scene_plan.json이 없습니다.")
    raise SystemExit(0)
data = json.loads(p.read_text(encoding="utf-8"))
rows = data.get("scene_plan") or []
print("🎞️ 최근 scene 계획")
print(f"파일: {p}")
print(f"scene 수: {len(rows)}")
for r in rows[:10]:
    print(f"- #{r.get('scene_index')} [{r.get('purpose')}] {str(r.get('line',''))[:80]}")
PY
""",
        timeout=60,
    ).strip()


def get_latest_tts_emotion_summary() -> str:
    return run_wsl(
        r"""
cd ${TODAYDDM_DIR} || exit 0
python3 - <<'PY'
import json
from pathlib import Path
p = Path("todayddm_resources/run_history/tts_emotion_map.json")
if not p.exists():
    print("tts_emotion_map.json이 없습니다.")
    raise SystemExit(0)
d = json.loads(p.read_text(encoding="utf-8"))
items = d.get("items") or []
emo = {}
dur = 0.0
for it in items:
    e = str(it.get("emotion","neutral"))
    emo[e] = emo.get(e, 0) + 1
    dur += float(it.get("duration") or 0.0)
print("🎙️ TTS 분석")
print(f"파일: {p}")
print(f"구간 수: {len(items)}")
print(f"추정 TTS 길이: {dur:.1f}초")
print("감정 태그:")
for k,v in sorted(emo.items(), key=lambda x: -x[1]):
    print(f"- {k}: {v}")
PY
""",
        timeout=60,
    ).strip()


def get_latest_retention_summary() -> str:
    return run_wsl(
        r"""
cd ${TODAYDDM_DIR} || exit 0
python3 - <<'PY'
import json
from pathlib import Path
paths=[]
for d in ["todayddm_output","todayddm_export","logs","todayddm_resources/run_history"]:
    p=Path(d)
    if not p.exists(): continue
    paths.extend([x for x in p.rglob("*quality_report*.json") if x.is_file()])
if not paths:
    print("retention 분석용 quality_report가 없습니다.")
    raise SystemExit(0)
paths.sort(key=lambda x: x.stat().st_mtime, reverse=True)
d=json.loads(paths[0].read_text(encoding="utf-8"))
print("🧠 Retention 분석")
print(f"파일: {paths[0]}")
print(f"retention_risk: {d.get('retention_risk','-')}")
print(f"estimated_retention: {d.get('estimated_retention','-')}")
print(f"estimated_watchtime: {d.get('estimated_watchtime','-')}")
print(f"retention_pattern_score: {d.get('retention_pattern_score','-')}")
PY
""",
        timeout=60,
    ).strip()


def get_latest_cta_summary() -> str:
    return run_wsl(
        r"""
cd ${TODAYDDM_DIR} || exit 0
python3 - <<'PY'
import json
from pathlib import Path
qp=[]
for d in ["todayddm_output","todayddm_export","logs","todayddm_resources/run_history"]:
    p=Path(d)
    if not p.exists(): continue
    qp.extend([x for x in p.rglob("*quality_report*.json") if x.is_file()])
if not qp:
    print("CTA 분석용 quality_report가 없습니다.")
    raise SystemExit(0)
qp.sort(key=lambda x: x.stat().st_mtime, reverse=True)
qd=json.loads(qp[0].read_text(encoding="utf-8"))
sp=Path("todayddm_resources/run_history/scene_plan.json")
cta_line=""
if sp.exists():
    sd=json.loads(sp.read_text(encoding="utf-8"))
    for r in (sd.get("scene_plan") or []):
        if str(r.get("purpose"))=="cta":
            cta_line=str(r.get("line",""))
            break
print("💬 CTA 분석")
print(f"cta_exists: {qd.get('cta_exists','-')}")
print(f"quality_grade: {qd.get('quality_grade','-')}")
print(f"문구: {cta_line or '(scene_plan cta 없음)'}")
PY
""",
        timeout=60,
    ).strip()


def get_todayddm_daily_ops_summary() -> str:
    return run_wsl(
        r"""
cd ${TODAYDDM_DIR} || exit 0
python3 - <<'PY'
import json
from pathlib import Path
from datetime import datetime
today=datetime.now().strftime("%Y-%m-%d")
mp4=0
for d in [Path("todayddm_export"), Path("todayddm_output")]:
    if not d.exists(): continue
    for p in d.rglob("*.mp4"):
        if today in datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d"):
            mp4 += 1
qpaths=[]
for d in ["todayddm_output","todayddm_export","logs","todayddm_resources/run_history"]:
    p=Path(d)
    if not p.exists(): continue
    qpaths.extend([x for x in p.rglob("*quality_report*.json") if x.is_file()])
grade="-"
if qpaths:
    qpaths.sort(key=lambda x: x.stat().st_mtime, reverse=True)
    try:
        grade = json.loads(qpaths[0].read_text(encoding="utf-8")).get("quality_grade","-")
    except Exception:
        grade = "-"
log_dir=Path("logs")
fail_logs=0
if log_dir.exists():
    for lp in log_dir.glob("*.log"):
        if today in datetime.fromtimestamp(lp.stat().st_mtime).strftime("%Y-%m-%d"):
            try:
                txt=lp.read_text(encoding="utf-8", errors="ignore")
                if any(k in txt for k in ["FAIL", "Traceback", "Exception", "ERROR"]):
                    fail_logs += 1
            except Exception:
                pass
print("📊 TodayDDM 일일 운영 요약")
print(f"생성 영상: {mp4}개")
print(f"최근 등급: {grade}")
print(f"실패 로그: {fail_logs}건")
PY
""",
        timeout=60,
    )
    queue = run_todayddm_cli_argv(["--mode", "job-queue"], timeout=60)
    proc = run_wsl(
        "ps -ef | grep -E 'todayddm_cli.py|todayddm_make.sh|ffmpeg|whisper|yt-dlp' | grep -v grep || true",
        timeout=30,
    )
    parts = [_.strip() for _ in [out.strip(), "현재 큐 상태:", trim_message(queue, 900), "", "프로세스 상태:", trim_message(proc, 900)] if _ is not None]
    parts.append("")
    parts.append("권장 조치:")
    parts.append("- 최근 영상 직접 검수")
    parts.append("- scene relevance 및 중반 pacing 확인")
    return "\n".join(parts)

def extract_selection_numbers(text: str) -> str:
    nums = re.findall(r"\d+", text)
    clean = []

    for n in nums:
        value = int(n)

        if 1 <= value <= 20 and str(value) not in clean:
            clean.append(str(value))

    return ",".join(clean)


def _acquire_long_task_lock(kind: str = "generic") -> bool:
    global NIGHT_RENDER_TEST_RUNNING
    global LONG_TODAYDDM_TASK_RUNNING
    if kind == "night":
        if NIGHT_RENDER_TEST_RUNNING:
            return False
        NIGHT_RENDER_TEST_RUNNING = True
        return True
    if LONG_TODAYDDM_TASK_RUNNING:
        return False
    LONG_TODAYDDM_TASK_RUNNING = True
    return True


def _release_long_task_lock(kind: str = "generic") -> None:
    global NIGHT_RENDER_TEST_RUNNING
    global LONG_TODAYDDM_TASK_RUNNING
    if kind == "night":
        NIGHT_RENDER_TEST_RUNNING = False
    else:
        LONG_TODAYDDM_TASK_RUNNING = False


def get_morning_render_report() -> str:
    latest_log = run_wsl(
        "cd ${TODAYDDM_DIR} && ls -t logs/night_render_test*.log 2>/dev/null | head -n 1",
        timeout=30,
    ).strip()
    out = ["🌅 야간 렌더 결과 보고"]
    if latest_log:
        out.append(f"최근 실행 로그: {latest_log}")
        out.append(trim_message(run_wsl(f"tail -n 60 {shlex.quote(latest_log)}", timeout=30), 1200))
    else:
        out.append("최근 야간 렌더 로그를 찾지 못했습니다.")
    out.append("")
    out.append("최근 생성 영상:")
    out.append(find_latest_todayddm_video() or "없음")
    out.append("")
    out.append("최근 품질 리포트:")
    out.append(get_latest_quality_report_summary())
    out.append("")
    out.append("최근 실패 요약:")
    out.append(get_recent_failure_log_summary(lines=80))
    return "\n".join(out)


async def send_video_by_linux_path(message, linux_path: str) -> bool:
    linux_path = linux_path.strip()

    if not linux_path:
        await message.reply_text("전송할 영상 경로가 없습니다.")
        return False

    win_path = wsl_path_to_windows_unc(linux_path)
    video_path = Path(win_path)

    if not video_path.exists():
        await message.reply_text(
            "영상은 생성된 것 같지만 Windows에서 파일을 열 수 없습니다.\n\n"
            f"WSL 경로:\n{linux_path}\n\n"
            f"Windows 경로:\n{win_path}"
        )
        return False

    try:
        with open(video_path, "rb") as video:
            await message.reply_video(
                video=video,
                caption="🎬 TodayDDM 영상 제작 완료"
            )
        return True
    except Exception as exc:
        await message.reply_text(
            "영상 전송 중 오류가 발생했습니다.\n\n"
            f"{exc}\n\n"
            f"영상 경로:\n{win_path}"
        )
        return False


async def send_latest_video_to_telegram_message(message):
    linux_path = find_latest_todayddm_video().strip()

    if not linux_path:
        await message.reply_text("완성된 영상 파일을 찾지 못했습니다.")
        return

    await message.reply_text("완성된 영상을 텔레그램으로 전송합니다.")
    await send_video_by_linux_path(message, linux_path)


TODAYDDM_QUEUE_REGISTERED_FOLLOWUP = (
    "🧵 작업 큐에 등록했습니다.\n"
    "영상 제작은 TodayDDM worker/cron이 처리하고, 완성되면 Telegram으로 자동 전송합니다."
)

# 완성 영상 감시: make 직접 / 큐 공통 상한
MONITOR_MAX_SECONDS = 6 * 3600
# 큐 감시: 대기·실행 작업 없음 + 이번 주기에 새 영상 없음이 연속일 때만 종료 (15s * N)
QUEUE_WATCH_STABLE_IDLE_ROUNDS = 24


async def start_todayddm_completion_monitor(
    app,
    chat_id: int,
    *,
    queue_watch: bool,
) -> bool:
    """
    완성 mp4 감시를 시작한다. 이미 TODAYDDM_RENDERING이면 False(중복 task 없음).
    """
    global TODAYDDM_RENDERING
    global TODAYDDM_JOB_START_EPOCH
    global SENT_VIDEO_PATHS
    global LAST_VIDEO_SENT

    if TODAYDDM_RENDERING:
        return False
    TODAYDDM_RENDERING = True
    TODAYDDM_JOB_START_EPOCH = time.time()
    SENT_VIDEO_PATHS = set(get_valid_video_paths_since(0))
    LAST_VIDEO_SENT = get_latest_video_path()
    asyncio.create_task(monitor_rendering_and_send(app, chat_id, queue_watch=queue_watch))
    return True


async def reply_queue_success_and_start_completion_monitor(
    query,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """make-queue 성공 후 안내 + 완성 영상 감시(큐 모드). 감시 시작 실패해도 큐 등록은 유지."""
    await query.message.reply_text(TODAYDDM_QUEUE_REGISTERED_FOLLOWUP)
    try:
        started = await start_todayddm_completion_monitor(
            context.application,
            query.message.chat.id,
            queue_watch=True,
        )
        if not started:
            await query.message.reply_text(
                "ℹ️ 완성 영상 감시가 이미 실행 중입니다. 완료 분은 그 감시로 전송됩니다."
            )
    except Exception as exc:
        await query.message.reply_text(
            "⚠️ 완성 영상 자동 전송 감시를 시작하지 못했습니다. "
            f"큐 등록은 정상입니다.\n\n{exc}"
        )


async def monitor_rendering_and_send(app, chat_id, *, queue_watch: bool = False):
    global TODAYDDM_RENDERING
    global LAST_VIDEO_SENT
    global TODAYDDM_JOB_START_EPOCH
    global SENT_VIDEO_PATHS

    last_status = ""
    idle_count = 0
    stable_queue_idle_rounds = 0
    monitor_started = time.time()
    monitor_deadline = monitor_started + MONITOR_MAX_SECONDS

    while TODAYDDM_RENDERING:
        try:
            if time.time() >= monitor_deadline:
                TODAYDDM_RENDERING = False
                await app.bot.send_message(
                    chat_id=chat_id,
                    text="⏱️ 완성 영상 감시 최대 시간(6시간)이 지나 종료합니다.",
                )
                break

            status = get_todayddm_status().strip()

            if status and status != last_status:
                last_status = status
                await app.bot.send_message(
                    chat_id=chat_id,
                    text="📡 작업 상태\n\n" + trim_message(status),
                )

            valid_videos = get_valid_video_paths_since(TODAYDDM_JOB_START_EPOCH)
            sent_this_tick = 0

            for latest_video in valid_videos:
                if latest_video in SENT_VIDEO_PATHS:
                    continue

                sent_this_tick += 1
                SENT_VIDEO_PATHS.add(latest_video)
                LAST_VIDEO_SENT = latest_video

                win_path = wsl_path_to_windows_unc(latest_video)
                video_path = Path(win_path)

                if video_path.exists():
                    await app.bot.send_message(
                        chat_id=chat_id,
                        text="🎬 검증 완료된 새 영상이 완성되었습니다. 전송합니다."
                    )

                    with open(video_path, "rb") as video:
                        await app.bot.send_video(
                            chat_id=chat_id,
                            video=video,
                            caption="TodayDDM 제작 완료"
                        )

            if not queue_watch:
                if "모든 영상 제작 완료" in status or "현재 작업 없음" in status:
                    TODAYDDM_RENDERING = False

                    if "모든 영상 제작 완료" in status:
                        await app.bot.send_message(
                            chat_id=chat_id,
                            text="🎉 모든 영상 제작이 완료되었습니다."
                        )
                    break

                if not is_todayddm_process_running():
                    idle_count += 1
                    if idle_count >= 3:
                        TODAYDDM_RENDERING = False
                        await app.bot.send_message(
                            chat_id=chat_id,
                            text="⚠️ TodayDDM 프로세스가 종료된 것으로 보입니다. 상태/로그를 확인하세요."
                        )
                        break
                else:
                    idle_count = 0
            else:
                pending = job_queue_has_pending_or_running()
                status_idle = "현재 작업 없음" in status

                if (
                    "모든 영상 제작 완료" in status
                    and not pending
                    and sent_this_tick == 0
                ):
                    TODAYDDM_RENDERING = False
                    await app.bot.send_message(
                        chat_id=chat_id,
                        text="🎉 모든 영상 제작이 완료되었습니다."
                    )
                    break

                if not pending and sent_this_tick == 0 and status_idle:
                    stable_queue_idle_rounds += 1
                else:
                    stable_queue_idle_rounds = 0

                if stable_queue_idle_rounds >= QUEUE_WATCH_STABLE_IDLE_ROUNDS:
                    TODAYDDM_RENDERING = False
                    await app.bot.send_message(
                        chat_id=chat_id,
                        text="📭 대기·실행 중인 큐 작업이 없고, 새 완성 영상도 없어 감시를 종료합니다.",
                    )
                    break

        except Exception as exc:
            print(f"[monitor_rendering_and_send 오류] {exc}")

        await asyncio.sleep(15)


# =========================================================
# Stock 자동화 자리
# =========================================================

def run_stock_placeholder() -> str:
    try:
        return run_todayddm_cli_argv(["--mode", "morning-render-report"], timeout=300)
    except Exception:
        return run_todayddm_cli_argv(["--mode", "db-summary"], timeout=120)


# =========================================================
# Telegram Command
# =========================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return

    chat_id = update.effective_chat.id

    await update.message.reply_text(
        "Telegram AI 관제봇입니다.\n\n"
        "일반 대화는 OpenAI API로 답변하고,\n"
        "TodayDDM 제작·큐·로그·상태는 기존 자동화 시스템으로 실행하며,\n"
        "OpenClaw는 상태 확인과 에이전트 실행용으로 사용합니다.\n\n"
        f"현재 chat_id: {chat_id}\n\n"
        "이제 명령어를 몰라도 됩니다.\n"
        "그냥 대화하듯이 말하세요.\n\n"
        "TodayDDM 예시:\n"
        "야간 렌더 테스트\n"
        "아침 보고\n"
        "품질 리포트 보여줘\n"
        "최근 실패 로그\n"
        "최근 생성 영상\n"
        "scene 계획 보여줘\n"
        "TTS 분석\n"
        "retention 분석\n"
        "CTA 분석\n"
        "오늘 시스템 상태 요약\n"
        "오늘 잘 나올 주제 추천\n"
        "오늘 트렌드 수집해줘\n"
        "후보 다시 보여줘\n"
        "1번 상세보기\n"
        "1번 소스검사\n"
        "1번 수익성 분석\n"
        "1번 승률 분석\n"
        "1번 PD검수\n"
        "1번 패키징 추천\n"
        "1번 수익화 전략\n"
        "1,3번 만들어줘 (B-roll 사전 점검 후 [수집 후 제작] / [그냥 제작] 선택)\n"
        "1번 B-roll 점검\n"
        "오늘 업로드 계획\n"
        "작업 큐 보여줘\n"
        "최근 영상 댓글 후속 소재 뽑아줘\n"
        "DB 요약\n"
        "채널 프로필\n"
        "최근 영상 목록\n"
        "실패한 것만 다시 만들어줘\n"
        "강아지 쇼츠 분석해줘\n"
        "B-roll 현황 / B-roll 재태깅 / city B-roll 수집\n"
        "money B-roll 테스트 / 1번 장면 테스트\n\n"
        "기타 예시:\n"
        "현재 상태 어때?\n"
        "작업 상태 알려줘\n"
        "실시간 로그 보여줘\n"
        "작업 중지\n"
        "완성 영상 보내줘\n"
        "주식 리포트 준비해줘\n\n"
        "관리 명령:\n"
        "/status - OpenClaw 상태 확인\n"
        "/h, /help - 전체 도움말(자세히)\n"
        "/menu - 작업 메뉴\n"
        "/morning_test - 아침 자동 수집 테스트\n"
        "/latest_video - 최신 완성 영상 전송\n"
        "/work_status - TodayDDM 작업 상태\n"
        "/work_log - TodayDDM 최근 작업 로그\n"
        "/tail_log - Windows 로그창 열기\n"
        "/stop_all - 전체 작업 강제 중지\n"
        "/kill - 전체 작업 강제 중지\n"
        "/help - 전체 도움말(자세히)"
    )


def _build_help_text() -> str:
    return (
        "📖 TodayDDM / Telegram AI 관제봇 도움말\n\n"
        "[기본]\n"
        "일반 대화·코드 질문: OpenAI API (AI_PROVIDER=openai 기본)\n"
        "/start — 첫 안내\n"
        "/h, /help — 이 도움말\n"
        "/menu — 버튼 메뉴\n"
        "/status — OpenClaw 상태 요약\n"
        "/work_status — TodayDDM 작업 상태\n"
        "/work_log — TodayDDM 최근 로그\n"
        "/latest_video — 최신 완성 영상 전송\n"
        "/stop_all, /kill — TodayDDM 관련 프로세스 일괄 종료\n\n"
        "[트렌드/후보]\n"
        "야간 렌더 테스트\n"
        "아침 보고\n"
        "품질 리포트 보여줘\n"
        "최근 실패 로그\n"
        "최근 생성 영상\n"
        "scene 계획 보여줘\n"
        "TTS 분석 / retention 분석 / CTA 분석\n"
        "오늘 시스템 상태 요약\n"
        "오늘 잘 나올 주제 추천\n"
        "오늘 트렌드 수집해줘\n"
        "후보 다시 보여줘\n"
        "1번 상세보기\n"
        "1번 소스검사\n\n"
        "[분석/검수]\n"
        "1번 승률 분석\n"
        "1번 PD검수\n"
        "1번 패키징 추천\n"
        "1번 수익성 분석\n"
        "1번 수익화 전략\n\n"
        "[제작/큐]\n"
        "1번 만들어줘 / 1,3번 만들어줘\n"
        "  → B-roll 사전 점검 메시지 후 [수집 후 제작] [그냥 제작] [취소] 버튼\n"
        "작업 큐 보여줘\n"
        "2번 작업 취소\n"
        "2번 작업 먼저\n"
        "실패 작업 다시\n"
        "러닝 작업 리셋 (큐에서 running → failed; 고착 복구)\n"
        "전체 작업 비워줘 (queued/cancelled 만; 이력은 job-clear-history)\n"
        "  크론 job-worker는 flock -n 으로 중복 방지 권장 → todayddm/README.md\n"
        "  /stop_all 시 프로세스 종료 후 job-reset-running도 실행합니다.\n\n"
        "[B-roll]\n"
        "1번 B-roll 점검 / 1,3번 브롤 점검 (사전 점검만, 제작 없음)\n"
        "B-roll 수집 / broll 수집 / 브롤 수집\n"
        "B-roll 현황 / broll summary / 브롤 요약 / B-roll 상태\n"
        "B-roll 재태깅 / 브롤 retag / broll-retag / 브롤 다시 분석\n"
        "B-roll 선택 테스트 (예: shock B-roll 테스트, money broll 테스트)\n"
        "city B-roll 수집 / money B-roll 수집\n"
        "shock B-roll 테스트 등 (감정: shock, money, fear, panic, news, tech, calm, stress)\n\n"
        "[Scene 편집]\n"
        "1번 장면 테스트\n"
        "scene 테스트 1번\n"
        "1번 편집 플랜 테스트\n"
        "1번 씬 테스트\n\n"
        "[운영]\n"
        "DB 요약\n"
        "오늘 업로드 계획\n"
        "채널 프로필\n"
        "최근 영상 목록\n"
        "최근 영상 댓글 후속 소재 뽑아줘\n\n"
        "[그 외]\n"
        "현재 상태 어때? / 작업 중지 / 실시간 로그 보여줘 / 완성 영상 보내줘 등 자연어도 동작합니다.\n"
        "CLI: python todayddm_cli.py --mode broll-precheck --select 1 [--json]\n"
        "TodayDDM 운영 런타임: Python 3.11 venv311 (README·migrate_to_venv311.sh)\n"
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return

    chat_id = update.effective_chat.id
    if _stale_text_route_skip(context, chat_id):
        return

    for part in split_long_message(_build_help_text(), limit=3500):
        if _stale_text_route_skip(context, chat_id):
            print(
                f"[STALE] stop sending split help request_id="
                f"{context.user_data.get(TEXT_ROUTE_REQUEST_ID_KEY)}",
                flush=True,
            )
            return
        await update.message.reply_text(part)


async def _handle_youtube_upload_callback(query, data: str) -> None:
    """Patch #43: 영상 업로드 콜백 처리.
    data 형식:
      yt_upload_pub:<stamp>     — Public 업로드
      yt_upload_unl:<stamp>     — Unlisted 업로드
      yt_upload_skip:<stamp>    — 무동작 (보류)
    """
    import asyncio as _asyncio
    try:
        action, _, stamp = data.partition(":")
    except Exception:
        return
    stamp = stamp.strip()
    if not stamp:
        return

    if action == "yt_upload_skip":
        try:
            await query.edit_message_caption(caption=f"❌ 업로드 보류 — todayddm_layered_{stamp}.mp4")
        except Exception:
            pass
        return

    privacy = "public" if action == "yt_upload_pub" else "unlisted"

    # 영상 파일 + 메타데이터 source 확인
    project_root = Path(__file__).resolve().parent
    video_path = project_root / "todayddm_output" / f"todayddm_layered_{stamp}.mp4"
    vs_path = project_root / "todayddm_resources" / f"voice_subtitles_{stamp}.json"

    if not video_path.exists():
        try:
            await query.edit_message_caption(caption=f"⚠️ 영상 파일 없음: {video_path.name}")
        except Exception:
            pass
        return

    # Patch #60: cap 체크를 caption 변경 전에 먼저 — 실패 시 원본 caption·버튼 그대로 유지
    # 사용자가 시간 지나면 같은 영상 메시지의 ✅ Public 버튼을 다시 클릭 가능
    try:
        from todayddm_youtube_uploader import can_upload_now as _cap_check
        allowed, reason = _cap_check()
    except Exception:
        allowed, reason = True, ""  # cap 모듈 import 실패 시 통과 (안전)
    if not allowed:
        # popup 알림 + reply 텍스트만 — 원본 메시지(영상 + 3개 버튼) 그대로 보존
        try:
            await query.answer(f"⏰ {reason}", show_alert=True)
        except Exception:
            pass
        try:
            await query.message.reply_text(
                f"⏰ 아직 업로드 불가\n{reason}\n\n"
                f"시간 지나면 위 영상의 ✅ Public 버튼 다시 클릭하세요."
            )
        except Exception:
            pass
        return  # caption 변경 X, 버튼 그대로

    # cap 통과 — 진행 표시 (이제 caption 변경)
    try:
        await query.edit_message_caption(caption=f"📤 업로드 중 (privacy={privacy})…\n📦 {video_path.name}")
    except Exception:
        pass

    # 백그라운드 task로 실행 (telegram timeout 방지)
    async def _bg_upload():
        try:
            # 토픽 추출 — voice_subtitles에서 첫 줄 사용
            topic_str = ""
            paragraph = ""
            if vs_path.exists():
                import json as _json
                try:
                    vs = _json.loads(vs_path.read_text(encoding="utf-8"))
                    lines = [t.get("text", "") for t in (vs.get("line_timings") or [])]
                    paragraph = " ".join(lines)
                    topic_str = lines[0][:40] if lines else ""
                except Exception:
                    pass

            # 메타데이터 + 업로드 (CPU·네트워크 무거움 — 스레드로 실행)
            loop = _asyncio.get_running_loop()
            def _do():
                from todayddm_youtube_uploader import generate_metadata, upload_video, can_upload_now
                # Patch #60: cap 재확인 (외부 호출 사이 시간 흐름 가능성 — race condition 보호)
                allowed2, reason2 = can_upload_now()
                if not allowed2:
                    return {"ok": False, "error": f"일일 cap/간격: {reason2}", "cap_blocked": True}
                try:
                    meta = generate_metadata(topic_str or "TodayDDM", paragraph)
                except Exception as exc:
                    meta = {
                        "title": (topic_str or "TodayDDM")[:50] + " #shorts",
                        "description": paragraph[:300] + "\n\n#shorts #지금뭐뜸",
                        "tags": [topic_str[:20] or "쇼츠", "쇼츠", "shorts"],
                        "category_id": "24",
                    }
                return upload_video(
                    video_path,
                    title=meta["title"],
                    description=meta["description"],
                    tags=meta["tags"],
                    category_id=meta["category_id"],
                    privacy=privacy,
                )

            result = await loop.run_in_executor(None, _do)

            # 결과 메시지
            if result.get("ok"):
                msg = (
                    f"✅ 업로드 완료 ({privacy})\n"
                    f"🎬 {result.get('title', '')[:60]}\n"
                    f"🔗 {result.get('shorts_url') or result.get('url', '')}"
                )
            elif result.get("cap_blocked"):
                # Patch #60: cap 미달 — 버튼 다시 클릭 안내
                msg = (
                    f"⏰ {result.get('error', '?')[:300]}\n\n"
                    f"위 영상의 ✅ Public 버튼은 그대로 유지됩니다.\n"
                    f"시간 지나면 다시 클릭하세요."
                )
            else:
                msg = f"⚠️ 업로드 실패: {result.get('error', '?')[:300]}"
            try:
                await query.message.reply_text(msg, disable_web_page_preview=False)
            except Exception:
                pass
        except Exception as exc:
            try:
                await query.message.reply_text(f"⚠️ 업로드 예외: {type(exc).__name__}: {exc}")
            except Exception:
                pass

    _asyncio.create_task(_bg_upload())


def _read_dashboard_url() -> Optional[str]:
    """Patch #12/#16: cloudflared 로그에서 외부 https URL 추출. 없으면 None.

    None이면 localhost URL 안내(PC만), 있으면 WebApp 버튼으로 텔레그램 안에서 열림.
    """
    import re
    log_path = Path.home() / "Library" / "Logs" / "todayddm" / "cloudflared.log"
    if not log_path.exists():
        return None
    try:
        size = log_path.stat().st_size
        with log_path.open("rb") as fh:
            fh.seek(max(0, size - 200 * 1024))
            tail = fh.read().decode("utf-8", errors="ignore")
    except Exception:
        return None
    matches = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", tail)
    return matches[-1] if matches else None


def _web_token() -> str:
    """Patch #29: 봇·웹앱 공통 derive token (BOT_TOKEN의 sha256 prefix).

    봇이 menu_button URL에 ?token=... 박아 텔레그램 미니앱 자동 인증.
    """
    import hashlib
    if not TOKEN:
        return ""
    return hashlib.sha256(("todayddm-web-dashboard|" + TOKEN).encode("utf-8")).hexdigest()[:32]


def _dashboard_url_with_token() -> Optional[str]:
    """외부 URL + ?token=... — 텔레그램 미니앱이 자동으로 인증 통과."""
    url = _read_dashboard_url()
    if not url:
        return None
    tok = _web_token()
    if not tok:
        return url
    sep = "?" if "?" not in url else "&"
    return f"{url}{sep}token={tok}"


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Patch #28: 침묵. 대화창 좌측 하단의 영구 메뉴 버튼(WebApp)을 사용."""
    return

    # ── 아래 옛 메뉴는 도달하지 않음 (참고용 보존) ──
    HDR = "menu_noop"  # 헤더 행은 클릭 무동작
    keyboard: List[List[InlineKeyboardButton]] = []
    if False:  # 비활성화 가드
        keyboard.append([InlineKeyboardButton("🌐 웹 대시보드 (열기)", web_app=WebAppInfo(url=""))])
    else:
        keyboard.append([InlineKeyboardButton("🌐 대시보드 URL 보기 (PC)", callback_data="dashboard_url")])
    keyboard += [
        # ── 🌟 운영 (자주 사용)
        [InlineKeyboardButton("━━━ 🌟 운영 ━━━", callback_data=HDR)],
        [
            InlineKeyboardButton("🌅 아침 보고", callback_data="todayddm_morning_report"),
            InlineKeyboardButton("🔥 트렌드 수집", callback_data="todayddm_collect"),
        ],
        [
            InlineKeyboardButton("📋 후보 목록", callback_data="todayddm_candidates"),
            InlineKeyboardButton("🎬 최신 영상", callback_data="send_latest_video"),
        ],
        [
            InlineKeyboardButton("🌙 야간 테스트", callback_data="todayddm_night_render_test"),
            InlineKeyboardButton("📼 최근 생성 영상", callback_data="todayddm_recent_generated_video"),
        ],
        # ── 🧵 작업 큐
        [InlineKeyboardButton("━━━ 🧵 작업 큐 ━━━", callback_data=HDR)],
        [
            InlineKeyboardButton("🧵 작업 큐", callback_data="todayddm_job_queue"),
            InlineKeyboardButton("📡 작업 상태", callback_data="todayddm_status"),
        ],
        [
            InlineKeyboardButton("🔁 실패 재대기", callback_data="todayddm_job_retry_failed"),
            InlineKeyboardButton("🔁 실패분 재시도", callback_data="todayddm_retry_failed"),
        ],
        [
            InlineKeyboardButton("🧹 대기 비우기", callback_data="todayddm_job_clear"),
            InlineKeyboardButton("🛑 전체 중지", callback_data="stop_all"),
        ],
        # ── 📊 분석 / 리포트
        [InlineKeyboardButton("━━━ 📊 분석 / 리포트 ━━━", callback_data=HDR)],
        [
            InlineKeyboardButton("🏆 품질 리포트", callback_data="todayddm_quality_report"),
            InlineKeyboardButton("📊 일일 요약", callback_data="todayddm_daily_summary"),
        ],
        [
            InlineKeyboardButton("🎙️ TTS 분석", callback_data="todayddm_tts_analysis"),
            InlineKeyboardButton("🧠 Retention", callback_data="todayddm_retention_analysis"),
        ],
        [
            InlineKeyboardButton("💬 CTA 분석", callback_data="todayddm_cta_analysis"),
            InlineKeyboardButton("🔥 쇼츠 전략", callback_data="todayddm_strategy"),
        ],
        # ── 🎞️ 제작 도구
        [InlineKeyboardButton("━━━ 🎞️ 제작 도구 ━━━", callback_data=HDR)],
        [
            InlineKeyboardButton("🎬 Scene 테스트", callback_data="todayddm_scene_test"),
            InlineKeyboardButton("🎞️ Scene 계획", callback_data="todayddm_scene_plan"),
        ],
        [
            InlineKeyboardButton("🎞️ B-roll 현황", callback_data="todayddm_broll_summary"),
            InlineKeyboardButton("🎯 B-roll 선택", callback_data="todayddm_broll_pick_test"),
        ],
        [
            InlineKeyboardButton("🧠 B-roll 재태깅", callback_data="todayddm_broll_retag"),
            InlineKeyboardButton("📈 Stock 상태", callback_data="stock_placeholder"),
        ],
        # ── ⚙️ 시스템 / 디버그
        [InlineKeyboardButton("━━━ ⚙️ 시스템 / 디버그 ━━━", callback_data=HDR)],
        [
            InlineKeyboardButton("📡 봇 상태", callback_data="todayddm_bot_status"),
            InlineKeyboardButton("🧵 Worker 상태", callback_data="todayddm_worker_status"),
        ],
        [
            InlineKeyboardButton("📜 최근 로그", callback_data="todayddm_log"),
            InlineKeyboardButton("⚠️ 실패 로그", callback_data="todayddm_failure_log"),
        ],
        [
            InlineKeyboardButton("🖥️ 실시간 로그창", callback_data="tail_log"),
            InlineKeyboardButton("📅 업로드 계획", callback_data="todayddm_channel_plan"),
        ],
        [
            InlineKeyboardButton("🧬 채널 프로필", callback_data="todayddm_channel_profile"),
            InlineKeyboardButton("📊 DB 요약", callback_data="todayddm_db_summary"),
        ],
        [
            InlineKeyboardButton("📼 최근 제작 영상 목록", callback_data="todayddm_recent_videos"),
        ],
    ]

    await update.message.reply_text(
        "원하는 작업을 선택하세요.\n(카테고리 헤더는 클릭해도 동작하지 않습니다)",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return

    chat_id = update.effective_chat.id
    if _stale_text_route_skip(context, chat_id):
        return

    await update.message.reply_text(summarize_todayddm_status())


async def work_status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return

    chat_id = update.effective_chat.id
    if _stale_text_route_skip(context, chat_id):
        return

    status = get_todayddm_status()
    if _stale_text_route_skip(context, chat_id):
        return

    await update.message.reply_text("📡 현재 작업 상태\n\n" + trim_message(status))


async def work_log_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return

    chat_id = update.effective_chat.id
    if _stale_text_route_skip(context, chat_id):
        return

    log = get_todayddm_latest_log_tail()
    if _stale_text_route_skip(context, chat_id):
        return

    await update.message.reply_text("📜 최근 작업 로그\n\n" + trim_message(log))


async def tail_log_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return

    chat_id = update.effective_chat.id
    open_tail_window()
    if _stale_text_route_skip(context, chat_id):
        return

    await update.message.reply_text(
        "🖥️ 로그 tail 안내:\n"
        f"터미널에서: tail -f {TODAYDDM_DIR}/logs/make_*.log"
    )


async def stop_all_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global TODAYDDM_RENDERING
    global TODAYDDM_WAITING_SELECTION

    if not await guard(update):
        return

    await update.message.reply_text("🛑 TodayDDM 전체 작업 종료 중...")

    output = stop_all_todayddm_processes()

    TODAYDDM_RENDERING = False
    TODAYDDM_WAITING_SELECTION = False

    await update.message.reply_text(trim_message(output))


async def morning_test(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global TODAYDDM_WAITING_SELECTION

    if not await guard(update):
        return

    chat_id = update.effective_chat.id
    if _stale_text_route_skip(context, chat_id):
        return

    await update.message.reply_text(
        "아침 자동 트렌드 수집 테스트를 시작합니다.\n"
        "TodayDDM 트렌드 20개를 수집합니다."
    )

    output = run_todayddm_collect()

    TODAYDDM_WAITING_SELECTION = True

    for part in split_long_message(output):
        if _stale_text_route_skip(context, chat_id):
            print(
                f"[STALE] stop sending split morning_test request_id="
                f"{context.user_data.get(TEXT_ROUTE_REQUEST_ID_KEY)}",
                flush=True,
            )
            return
        await update.message.reply_text(part)

    if _stale_text_route_skip(context, chat_id):
        return

    await update.message.reply_text(
        "만들 영상 번호를 입력하세요.\n"
        "예: 1,3,7\n\n"
        "입력하면 작업 큐 등록 전 승인 버튼을 띄우겠습니다.\n"
        "추가 명령:\n"
        "후보 다시 보여줘\n"
        "1번 상세보기\n"
        "1번 소스검사"
    )


async def latest_video_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return

    chat_id = update.effective_chat.id
    if _stale_text_route_skip(context, chat_id):
        return

    await send_latest_video_to_telegram_message(update.message)


# =========================================================
# Callback 버튼 처리
# =========================================================

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global TODAYDDM_WAITING_SELECTION
    global TODAYDDM_RENDERING
    global LAST_VIDEO_SENT
    global TODAYDDM_JOB_START_EPOCH
    global SENT_VIDEO_PATHS

    query = update.callback_query
    await query.answer()

    if not is_allowed(update):
        await query.edit_message_text("허용되지 않은 사용자입니다.")
        return

    data = query.data

    # Patch #8: 카테고리 헤더 버튼은 무동작 (시각 구분용)
    if data == "menu_noop":
        return

    # Patch #28/#43: OFF 모드 — 일부 callback 화이트리스트
    # · dashboard_url: 웹 안내 (아래 분기)
    # · make_cancel: 큐 취소
    # · yt_upload_*: YouTube 업로드 (Patch #43)
    WEB_REDIRECT_PASS = {"dashboard_url", "make_cancel"}
    if data.startswith("yt_upload_"):
        await _handle_youtube_upload_callback(query, data)
        return
    if data not in WEB_REDIRECT_PASS:
        return

    # Patch #12: 외부 URL 없을 때 localhost 안내
    if data == "dashboard_url":
        web_url = _read_dashboard_url()
        if web_url:
            text = (
                "🌐 웹 대시보드\n\n"
                f"외부: {web_url}\n"
                "내부: http://127.0.0.1:8765 (이 Mac에서만)\n\n"
                "/menu 의 '🌐 웹 대시보드' 버튼을 누르면 텔레그램 안에서도 열립니다."
            )
        else:
            text = (
                "🌐 웹 대시보드\n\n"
                "내부: http://127.0.0.1:8765 (이 Mac PC 브라우저에서 열기)\n"
                "외부: cloudflared 미가동 → 모바일/외부 접근 불가\n\n"
                "외부 노출 원하면 cloudflared LaunchAgent 활성화 필요."
            )
        await query.edit_message_text(text, disable_web_page_preview=True)
        return

    if data == "todayddm_night_render_test":
        if not _acquire_long_task_lock("night"):
            await query.edit_message_text("⚠️ 현재 야간 렌더 테스트가 실행 중입니다.")
            return
        await query.edit_message_text("🌙 야간 렌더 테스트를 시작합니다.")
        try:
            output = run_todayddm_cli_argv(
                [
                    "--mode", "night-render-test",
                    "--max-count", "1",
                    "--min-score", "50",
                    "--allow-medium-risk", "true",
                    "--refresh",
                ],
                timeout=6 * 60 * 60,
            )
            for part in split_long_message(output):
                await query.message.reply_text(part)
        finally:
            _release_long_task_lock("night")
        return

    if data == "todayddm_morning_report":
        await query.edit_message_text("🌅 야간 렌더 결과를 정리합니다.")
        try:
            text = run_todayddm_cli_argv(["--mode", "morning-render-report"], timeout=300)
        except Exception:
            text = get_morning_render_report()
        for part in split_long_message(text):
            await query.message.reply_text(part)
        return

    if data == "todayddm_quality_report":
        await query.edit_message_text("🏆 품질 리포트를 확인합니다.")
        for part in split_long_message(get_latest_quality_report_summary()):
            await query.message.reply_text(part)
        return

    if data == "todayddm_failure_log":
        await query.edit_message_text("⚠️ 최근 실패 로그를 확인합니다.")
        for part in split_long_message(get_recent_failure_log_summary()):
            await query.message.reply_text(part)
        return

    if data == "todayddm_recent_generated_video":
        await query.edit_message_text("🎬 최근 생성 영상을 확인합니다.")
        summary = run_todayddm_cli_argv(["--mode", "recent-videos"], timeout=300)
        await query.message.reply_text(trim_message(summary, 2500))
        await send_latest_video_to_telegram_message(query.message)
        return

    if data == "todayddm_scene_plan":
        await query.edit_message_text("🎞️ Scene 계획을 확인합니다.")
        for part in split_long_message(get_latest_scene_plan_summary()):
            await query.message.reply_text(part)
        return

    if data == "todayddm_tts_analysis":
        await query.edit_message_text("🎙️ TTS 분석을 확인합니다.")
        for part in split_long_message(get_latest_tts_emotion_summary()):
            await query.message.reply_text(part)
        return

    if data == "todayddm_retention_analysis":
        await query.edit_message_text("🧠 Retention 분석을 확인합니다.")
        for part in split_long_message(get_latest_retention_summary()):
            await query.message.reply_text(part)
        return

    if data == "todayddm_cta_analysis":
        await query.edit_message_text("💬 CTA 분석을 확인합니다.")
        for part in split_long_message(get_latest_cta_summary()):
            await query.message.reply_text(part)
        return

    if data == "todayddm_worker_status":
        await query.edit_message_text("🧵 Worker 상태를 확인합니다.")
        status = get_todayddm_status()
        proc = run_wsl(
            "ps -ef | grep -E 'todayddm_cli.py|todayddm_make.sh|ffmpeg|whisper|yt-dlp' | grep -v grep || true",
            timeout=30,
        )
        queue = run_todayddm_cli_argv(["--mode", "job-queue"], timeout=60)
        text = (
            "🎬 현재 렌더/worker 상태\n\n"
            f"[current_status.txt]\n{trim_message(status, 1000)}\n\n"
            f"[프로세스]\n{trim_message(proc, 1000)}\n\n"
            f"[작업 큐]\n{trim_message(queue, 1200)}"
        )
        for part in split_long_message(text):
            await query.message.reply_text(part)
        return

    if data == "todayddm_daily_summary":
        await query.edit_message_text("📊 일일 운영 요약을 생성합니다.")
        for part in split_long_message(get_todayddm_daily_ops_summary()):
            await query.message.reply_text(part)
        return

    if data == "todayddm_strategy":
        await query.edit_message_text("🔥 오늘 쇼츠 전략을 계산합니다.")
        cands = run_todayddm_cli_argv(["--mode", "candidates"], timeout=300)
        plan = run_todayddm_cli_argv(["--mode", "channel-plan"], timeout=300)
        text = "🔥 오늘 쇼츠 전략\n\n[후보]\n" + trim_message(cands, 1700) + "\n\n[업로드 계획]\n" + trim_message(plan, 1700)
        for part in split_long_message(text):
            await query.message.reply_text(part)
        return

    if data in ("status", "todayddm_bot_status"):
        await query.edit_message_text("TodayDDM 상태를 확인합니다.")
        await query.message.reply_text(summarize_todayddm_status())
        return

    if data == "todayddm_status":
        await query.edit_message_text("TodayDDM 작업 상태를 확인합니다.")
        status = get_todayddm_status()
        await query.message.reply_text("📡 현재 작업 상태\n\n" + trim_message(status))
        return

    if data == "todayddm_log":
        await query.edit_message_text("TodayDDM 최근 로그를 확인합니다.")
        log = get_todayddm_latest_log_tail()
        await query.message.reply_text("📜 최근 작업 로그\n\n" + trim_message(log))
        return

    if data == "todayddm_candidates":
        await query.edit_message_text("TodayDDM 후보 목록을 확인합니다.")
        output = run_todayddm_cli_argv(["--mode", "candidates"], timeout=300)
        for part in split_long_message(output):
            await query.message.reply_text(part)
        return

    if data == "todayddm_recent_videos":
        await query.edit_message_text("최근 제작 영상 목록을 확인합니다.")
        output = run_todayddm_cli_argv(["--mode", "recent-videos"], timeout=300)
        for part in split_long_message(output):
            await query.message.reply_text(part)
        return

    if data == "todayddm_broll_summary":
        await query.edit_message_text("B-roll 현황(broll-summary)을 확인합니다.")
        try:
            output = run_todayddm_cli_argv(["--mode", "broll-summary"], timeout=300)
        except subprocess.TimeoutExpired:
            await query.message.reply_text("⏱️ B-roll 현황 조회 시간이 초과됐습니다.")
            return
        except Exception as exc:
            await query.message.reply_text(f"❌ B-roll 현황 실행 실패\n\n{exc}")
            return
        for part in split_long_message(output):
            await query.message.reply_text(part)
        return

    if data == "todayddm_broll_retag":
        if not _acquire_long_task_lock("generic"):
            await query.edit_message_text("⚠️ 현재 긴 작업이 실행 중입니다. 완료 후 다시 시도하세요.")
            return
        await query.edit_message_text("B-roll 재태깅(broll-retag)을 실행합니다. 오래 걸릴 수 있습니다.")
        try:
            output = run_todayddm_cli_argv(["--mode", "broll-retag"], timeout=60 * 60)
        except subprocess.TimeoutExpired:
            await query.message.reply_text("⏱️ B-roll 재태깅 실행 시간이 초과됐습니다.")
            return
        except Exception as exc:
            await query.message.reply_text(f"❌ B-roll 재태깅 실행 실패\n\n{exc}")
            return
        finally:
            _release_long_task_lock("generic")
        for part in split_long_message(output):
            await query.message.reply_text(part)
        return

    if data == "todayddm_broll_pick_test":
        await query.edit_message_text(
            "B-roll 선택 테스트(broll-pick-test) 기본값: emotion=money, keyword=city"
        )
        try:
            output = run_todayddm_cli_argv(
                ["--mode", "broll-pick-test", "--emotion", "money", "--keyword", "city"],
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            await query.message.reply_text("⏱️ B-roll 선택 테스트 실행 시간이 초과됐습니다.")
            return
        except Exception as exc:
            await query.message.reply_text(f"❌ B-roll 선택 테스트 실행 실패\n\n{exc}")
            return
        for part in split_long_message(output):
            await query.message.reply_text(part)
        return

    if data == "todayddm_scene_test":
        await query.edit_message_text("Scene 테스트(scene-test) 후보 1번을 실행합니다.")
        try:
            output = run_todayddm_cli_argv(["--mode", "scene-test", "--select", "1"], timeout=300)
        except subprocess.TimeoutExpired:
            await query.message.reply_text("⏱️ Scene 테스트 실행 시간이 초과됐습니다.")
            return
        except Exception as exc:
            await query.message.reply_text(f"❌ Scene 테스트 실행 실패\n\n{exc}")
            return
        for part in split_long_message(output):
            await query.message.reply_text(part)
        return

    cli_menu_modes = {
        "todayddm_channel_plan": ("오늘 업로드 계획을 확인합니다.", ["--mode", "channel-plan"]),
        "todayddm_db_summary": ("운영 DB 요약을 확인합니다.", ["--mode", "db-summary"]),
        "todayddm_job_queue": ("작업 큐를 확인합니다.", ["--mode", "job-queue"]),
        "todayddm_job_retry_failed": ("실패 작업을 다시 대기열에 넣습니다.", ["--mode", "job-retry-failed"]),
        "todayddm_job_clear": ("대기 작업을 비웁니다.", ["--mode", "job-clear"]),
        "todayddm_channel_profile": ("채널 프로필을 확인합니다.", ["--mode", "channel-profile"]),
    }

    if data in cli_menu_modes:
        message, argv = cli_menu_modes[data]
        acquired_long = False
        if data == "todayddm_job_retry_failed":
            acquired_long = _acquire_long_task_lock("generic")
            if not acquired_long:
                await query.edit_message_text("⚠️ 현재 긴 작업이 실행 중입니다. 완료 후 다시 시도하세요.")
                return
        await query.edit_message_text(message)
        try:
            output = run_todayddm_cli_argv(argv, timeout=300)
        finally:
            if acquired_long:
                _release_long_task_lock("generic")
        for part in split_long_message(output):
            await query.message.reply_text(part)
        return

    if data == "todayddm_retry_failed":
        if not _acquire_long_task_lock("generic"):
            await query.edit_message_text("⚠️ 현재 긴 작업이 실행 중입니다. 완료 후 다시 시도하세요.")
            return
        if TODAYDDM_RENDERING:
            _release_long_task_lock("generic")
            await query.edit_message_text("이미 영상 제작 작업이 진행 중입니다.")
            return

        await start_todayddm_completion_monitor(
            context.application,
            query.message.chat.id,
            queue_watch=False,
        )

        await query.edit_message_text("실패한 항목만 재시도합니다.")
        open_tail_window()

        try:
            output = run_todayddm_cli_argv(["--mode", "retry-failed"], timeout=60)
        finally:
            _release_long_task_lock("generic")
        await query.message.reply_text("🔁 실패분 재시도 시작\n\n" + trim_message(output))

        return

    if data == "tail_log":
        await query.edit_message_text("Windows 실시간 로그창을 엽니다.")
        open_tail_window()
        await query.message.reply_text(
            "🖥️ Windows CMD 실시간 로그창을 열었습니다.\n"
            "원격접속 화면에서 새 창을 확인하세요."
        )
        return

    if data == "stop_all":
        await query.edit_message_text("🛑 TodayDDM 전체 작업 종료 중...")
        output = stop_all_todayddm_processes()

        TODAYDDM_RENDERING = False
        TODAYDDM_WAITING_SELECTION = False

        await query.message.reply_text(trim_message(output))
        return

    if data == "stock_placeholder":
        await query.edit_message_text("주식 자동화 준비 상태를 확인합니다.")
        output = run_stock_placeholder()
        await query.message.reply_text(trim_message(output))
        return

    if data == "todayddm_collect":
        if not _acquire_long_task_lock("generic"):
            await query.edit_message_text("⚠️ 현재 긴 작업이 실행 중입니다. 완료 후 다시 시도하세요.")
            return
        await query.edit_message_text(
            "TodayDDM 트렌드 20개를 수집합니다.\n"
            "시간이 조금 걸릴 수 있습니다."
        )

        try:
            output = run_todayddm_collect()
        finally:
            _release_long_task_lock("generic")

        TODAYDDM_WAITING_SELECTION = True

        for part in split_long_message(output):
            await query.message.reply_text(part)

        await query.message.reply_text(
            "만들 영상 번호를 입력하세요.\n"
            "예: 1,3,7\n\n"
            "예: 1번 만들어줘 → B-roll 사전 점검 후 [수집 후 제작] / [그냥 제작]을 선택합니다.\n"
            "추가 명령:\n"
            "후보 다시 보여줘\n"
            "1번 상세보기\n"
            "1번 소스검사\n"
            "1번 B-roll 점검"
        )
        return

    if data.startswith("broll_skip_make:"):
        selection = re.sub(r"[^0-9,]", "", data.split(":", 1)[1])
        if not selection:
            await query.edit_message_text("선택 번호가 없습니다.")
            return
        await query.edit_message_text(
            f"{selection.replace(',', ', ')}번 — 작업 큐에 넣습니다 (B-roll 수집·재태깅 생략)."
        )
        try:
            output = run_todayddm_cli_argv(
                ["--mode", "make-queue", "--select", selection],
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            await query.message.reply_text("⏱️ make-queue(300초) 시간이 초과됐습니다.")
            TODAYDDM_WAITING_SELECTION = False
            return
        except Exception as exc:
            await query.message.reply_text(f"❌ make-queue 실패\n\n{exc}")
            TODAYDDM_WAITING_SELECTION = False
            return
        TODAYDDM_WAITING_SELECTION = False
        for part in split_long_message(output):
            await query.message.reply_text(part)
        await reply_queue_success_and_start_completion_monitor(query, context)
        return

    if data.startswith("broll_skip_retag_make:"):
        selection = re.sub(r"[^0-9,]", "", data.split(":", 1)[1])
        if not selection:
            await query.edit_message_text("선택 번호가 없습니다.")
            return
        await query.edit_message_text(
            f"{selection.replace(',', ', ')}번 — 재태깅 생략 후 작업 큐에 넣습니다."
        )
        try:
            output = run_todayddm_cli_argv(
                ["--mode", "make-queue", "--select", selection],
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            await query.message.reply_text("⏱️ make-queue(300초) 시간이 초과됐습니다.")
            TODAYDDM_WAITING_SELECTION = False
            return
        except Exception as exc:
            await query.message.reply_text(f"❌ make-queue 실패\n\n{exc}")
            TODAYDDM_WAITING_SELECTION = False
            return
        TODAYDDM_WAITING_SELECTION = False
        for part in split_long_message(output):
            await query.message.reply_text(part)
        await reply_queue_success_and_start_completion_monitor(query, context)
        return

    if data.startswith("broll_collect_make:"):
        selection = re.sub(r"[^0-9,]", "", data.split(":", 1)[1])
        if not selection:
            await query.edit_message_text("선택 번호가 없습니다.")
            return
        await query.edit_message_text(
            f"{selection.replace(',', ', ')}번 — 부족 B-roll 수집 → 재태깅 → 큐 등록을 진행합니다."
        )
        missing: list[str] = []
        try:
            raw = run_todayddm_cli_argv(
                ["--mode", "broll-precheck", "--select", selection, "--json"],
                timeout=300,
            )
            pre = _parse_json_object_from_cli_stdout(raw)
            missing = list(pre.get("missing_keywords") or [])
        except Exception as exc:
            await query.message.reply_text(f"⚠️ 사전 점검 재조회 실패(수집 키워드 불명): {exc}")

        if missing:
            kw_csv = ",".join(missing)
            try:
                coll = run_todayddm_cli_argv(
                    ["--mode", "collect-broll", "--keyword", kw_csv],
                    timeout=60 * 60,
                )
                await query.message.reply_text("📥 collect-broll 결과:\n\n" + trim_message(coll))
            except subprocess.TimeoutExpired:
                await query.message.reply_text("⏱️ collect-broll(1시간) 시간이 초과됐습니다.")
            except Exception as exc:
                await query.message.reply_text(f"❌ collect-broll 실패\n\n{exc}")

        retag_err = None
        try:
            ret = run_todayddm_cli_argv(["--mode", "broll-retag"], timeout=60 * 60)
            await query.message.reply_text("🧠 broll-retag 결과:\n\n" + trim_message(ret))
        except subprocess.TimeoutExpired:
            retag_err = "broll-retag(1시간) 시간 초과"
        except Exception as exc:
            retag_err = str(exc)

        if retag_err:
            await query.message.reply_text(
                f"⚠️ 재태깅 문제: {retag_err}\n"
                "그냥 작업 큐에만 넣을까요?"
            )
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "⏭️ 재태깅 생략하고 큐 등록",
                            callback_data=f"broll_skip_retag_make:{selection}",
                        )
                    ],
                    [InlineKeyboardButton("❌ 취소", callback_data="make_cancel")],
                ]
            )
            await query.message.reply_text("선택:", reply_markup=kb)
            return

        try:
            output = run_todayddm_cli_argv(
                ["--mode", "make-queue", "--select", selection],
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            await query.message.reply_text("⏱️ make-queue(300초) 시간이 초과됐습니다.")
            TODAYDDM_WAITING_SELECTION = False
            return
        except Exception as exc:
            await query.message.reply_text(f"❌ make-queue 실패\n\n{exc}")
            TODAYDDM_WAITING_SELECTION = False
            return
        TODAYDDM_WAITING_SELECTION = False
        for part in split_long_message(output):
            await query.message.reply_text(part)
        await reply_queue_success_and_start_completion_monitor(query, context)
        return

    if data.startswith("queue_confirm:"):
        selection = re.sub(r"[^0-9,]", "", data.split(":", 1)[1])

        if not selection:
            await query.edit_message_text("작업 큐에 넣을 선택 번호가 없습니다.")
            return

        await query.edit_message_text(f"{selection}번 영상을 작업 큐에 넣습니다.")

        try:
            output = run_todayddm_cli_argv(
                ["--mode", "make-queue", "--select", selection],
                timeout=300,
            )
        except subprocess.TimeoutExpired:
            await query.message.reply_text("⏱️ TodayDDM 작업 큐 등록 시간이 초과됐습니다.")
            return
        except Exception as exc:
            await query.message.reply_text(f"❌ TodayDDM 작업 큐 등록 실패\n\n{exc}")
            return

        TODAYDDM_WAITING_SELECTION = False

        for part in split_long_message(output):
            await query.message.reply_text(part)

        await reply_queue_success_and_start_completion_monitor(query, context)
        return

    if data.startswith("make_confirm:"):
        selection = data.split(":", 1)[1]

        if TODAYDDM_RENDERING:
            await query.edit_message_text(
                "이미 영상 제작 작업이 진행 중입니다.\n"
                "현재 상태가 궁금하면 '현재 상태 어때?'라고 입력하세요."
            )
            return

        await start_todayddm_completion_monitor(
            context.application,
            query.message.chat.id,
            queue_watch=False,
        )

        await query.edit_message_text(
            f"{selection}번 영상 제작을 시작합니다.\n"
            "백그라운드에서 1개씩 순차 제작합니다.\n"
            "완성될 때마다 영상을 전송합니다."
        )

        open_tail_window()

        output = run_todayddm_make(selection)

        await query.message.reply_text(
            "🎬 백그라운드 렌더링 시작\n\n"
            + trim_message(output)
        )

        TODAYDDM_WAITING_SELECTION = False

        return

    if data == "make_cancel":
        TODAYDDM_WAITING_SELECTION = False
        await query.edit_message_text("영상 제작을 취소했습니다.")
        return

    if data == "send_latest_video":
        await query.edit_message_text("최신 완성 영상을 찾고 있습니다.")
        await send_latest_video_to_telegram_message(query.message)
        return


# =========================================================
# 자연어 대화 처리
# =========================================================

async def _dispatch_slash_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE, user_message: str
) -> bool:
    """Telegram slash command를 텍스트 메시지로 받은 경우에만 처리한다."""
    t = user_message.strip()
    if not t.startswith("/"):
        return False
    token = t.split()[0]
    cmd = token.split("@", 1)[0].lower()
    handlers = {
        "/start": start,
        "/help": help_command,
        "/h": help_command,
        "/menu": menu_command,
        "/status": status_command,
        "/work_status": work_status_command,
        "/work_log": work_log_command,
        "/latest_video": latest_video_command,
        "/stop_all": stop_all_command,
        "/kill": stop_all_command,
        "/morning_test": morning_test,
        "/tail_log": tail_log_command,
    }
    fn = handlers.get(cmd)
    if not fn:
        return False
    print(f"[ROUTE] slash:{cmd}", flush=True)
    await fn(update, context)
    return True


def _is_todayddm_status_natural_language(user_message: str) -> bool:
    t = (user_message or "").strip()
    tl = t.lower()
    if "todayddm" in tl and "상태" in t:
        return True
    if t in ("상태", "현재 상태", "봇 상태"):
        return True
    return False


async def route_user_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE, user_message: str
) -> bool:
    """
    사용자 자연어 메시지를 내부 명령인지 일반 대화인지 판단한다.
    처리했으면 True, 일반 대화로 넘겨야 하면 False를 반환한다.

    Patch #25: OFF 모드 — 모든 사용자 입력은 웹 대시보드 안내로 통합.
    아래 본체 라우팅 로직(슬래시/자연어 33개 분기 등)은 무력화.
    """
    global TODAYDDM_WAITING_SELECTION
    global TODAYDDM_RENDERING

    # Patch #28: 봇 완전 push-only — 대화창 좌측 메뉴 버튼(WebApp)이 있으므로 응답 X
    # 자동 푸시(morning, queue 완료 영상)는 별도 함수라 그대로 동작
    return True

    # ── 아래 본체는 도달하지 않음 (보존만) ──
    if await _dispatch_slash_command(update, context, user_message):
        return True

    handled_natural = await handle_todayddm_cli_natural_command(update, user_message, context)
    if handled_natural:
        print("[ROUTE] todayddm:natural_command", flush=True)
        return True

    msg = user_message.strip()
    msg_l = msg.lower()

    # 3) 긴 작업 명령
    if any(k in msg for k in ["야간 렌더 테스트", "밤 렌더 테스트", "실제 영상 테스트", "영상 생성 테스트", "렌더 테스트 돌려줘"]):
        print("[ROUTE] todayddm:night-render-test", flush=True)
        if not _acquire_long_task_lock("night"):
            await update.message.reply_text("⚠️ 현재 야간 렌더 테스트가 실행 중입니다.")
            return True
        try:
            await update.message.reply_text(
                "🌙 야간 렌더 테스트를 시작합니다.\n실제 Shorts 영상 생성과 렌더링을 수행합니다."
            )
            output = run_todayddm_cli_argv(
                [
                    "--mode", "night-render-test",
                    "--max-count", "1",
                    "--min-score", "50",
                    "--allow-medium-risk", "true",
                    "--refresh",
                ],
                timeout=6 * 60 * 60,
            )
            for part in split_long_message(output, limit=3500):
                await update.message.reply_text(part)
        finally:
            _release_long_task_lock("night")
        return True

    if any(k in msg for k in ["아침 보고", "야간 결과 보여줘", "밤에 만든 영상 보여줘", "밤 결과 보여줘", "야간 렌더 결과"]):
        print("[ROUTE] todayddm:morning-report", flush=True)
        try:
            report = run_todayddm_cli_argv(["--mode", "morning-render-report"], timeout=300)
        except Exception:
            report = get_morning_render_report()
        for part in split_long_message(report, limit=3500):
            await update.message.reply_text(part)
        return True

    # 4) 품질/보고/로그/분석
    if any(k in msg for k in ["최근 생성 영상", "최근 만든 영상", "최근 영상 보내줘", "방금 만든 영상 보내줘", "최신 완성 영상"]):
        print("[ROUTE] todayddm:recent-generated-video", flush=True)
        summary = run_todayddm_cli_argv(["--mode", "recent-videos"], timeout=300)
        await update.message.reply_text("🎬 최근 생성 영상 목록\n\n" + trim_message(summary, 2500))
        await send_latest_video_to_telegram_message(update.message)
        return True

    if any(k in msg_l for k in ["품질 리포트 보여줘", "최근 품질 리포트", "퀄리티 리포트", "영상 품질 분석", "quality report"]):
        print("[ROUTE] todayddm:quality-report", flush=True)
        text = get_latest_quality_report_summary()
        for part in split_long_message(text, limit=3500):
            await update.message.reply_text(part)
        return True

    if any(k in msg for k in ["최근 실패 로그", "실패 로그 보여줘", "렌더 실패 로그", "에러 로그 보여줘", "오늘 실패 원인"]):
        print("[ROUTE] todayddm:failure-log", flush=True)
        text = get_recent_failure_log_summary(lines=120)
        for part in split_long_message(text, limit=3500):
            await update.message.reply_text(part)
        return True

    if any(k in msg for k in ["최근 대본 보여줘", "대본 보여줘"]):
        print("[ROUTE] todayddm:script-summary", flush=True)
        text = run_wsl(
            "cd ${TODAYDDM_DIR} && "
            "python3 - <<'PY'\n"
            "import json\n"
            "from pathlib import Path\n"
            "p=Path('todayddm_resources/run_history/scene_plan.json')\n"
            "if not p.exists():\n"
            "  print('최근 대본/scene_plan을 찾지 못했습니다.')\n"
            "  raise SystemExit(0)\n"
            "d=json.loads(p.read_text(encoding='utf-8'))\n"
            "print('📝 최근 대본 요약')\n"
            "print('hook:', d.get('hook',''))\n"
            "print('ending:', d.get('ending',''))\n"
            "print('cta:', d.get('cta',''))\n"
            "for i,b in enumerate((d.get('beats') or [])[:8],1):\n"
            "  print(f'- beat{i}: {b}')\n"
            "PY",
            timeout=60,
        )
        await update.message.reply_text(trim_message(text, 3500))
        return True

    if any(k in msg for k in ["최근 scene 계획", "scene 계획 보여줘", "장면 계획 보여줘"]):
        print("[ROUTE] todayddm:scene-plan", flush=True)
        for part in split_long_message(get_latest_scene_plan_summary(), limit=3500):
            await update.message.reply_text(part)
        return True

    if any(k in msg for k in ["retention 분석", "리텐션 분석"]):
        print("[ROUTE] todayddm:retention-analysis", flush=True)
        for part in split_long_message(get_latest_retention_summary(), limit=3500):
            await update.message.reply_text(part)
        return True

    if any(k in msg for k in ["CTA 분석", "댓글 유도 분석"]):
        print("[ROUTE] todayddm:cta-analysis", flush=True)
        for part in split_long_message(get_latest_cta_summary(), limit=3500):
            await update.message.reply_text(part)
        return True

    if any(k in msg for k in ["TTS 분석", "음성 분석"]):
        print("[ROUTE] todayddm:tts-analysis", flush=True)
        for part in split_long_message(get_latest_tts_emotion_summary(), limit=3500):
            await update.message.reply_text(part)
        return True

    # 5) worker/status/queue
    if any(k in msg for k in ["현재 렌더 상태", "렌더 상태", "ffmpeg 상태", "worker 상태", "현재 worker 상태"]):
        print("[ROUTE] todayddm:worker-status", flush=True)
        status = get_todayddm_status()
        proc = run_wsl(
            "ps -ef | grep -E 'todayddm_cli.py|todayddm_make.sh|ffmpeg|whisper|yt-dlp' | grep -v grep || true",
            timeout=30,
        )
        queue = run_todayddm_cli_argv(["--mode", "job-queue"], timeout=60)
        text = (
            "🎬 현재 렌더/worker 상태\n\n"
            f"[current_status.txt]\n{trim_message(status, 1000)}\n\n"
            f"[프로세스]\n{trim_message(proc, 1000)}\n\n"
            f"[작업 큐]\n{trim_message(queue, 1200)}"
        )
        for part in split_long_message(text, limit=3500):
            await update.message.reply_text(part)
        return True

    if any(k in msg for k in ["업로드 대기", "업로드 계획", "오늘 업로드 계획"]):
        print("[ROUTE] todayddm:upload-plan", flush=True)
        output = run_todayddm_cli_argv(["--mode", "channel-plan"], timeout=300)
        for part in split_long_message(output, limit=3500):
            await update.message.reply_text(part)
        return True

    if any(k in msg for k in ["최근 업로드", "업로드 기록"]):
        print("[ROUTE] todayddm:recent-uploads-fallback", flush=True)
        output = run_todayddm_cli_argv(["--mode", "recent-videos"], timeout=300)
        for part in split_long_message(output, limit=3500):
            await update.message.reply_text(part)
        return True

    if "업로드 테스트" in msg:
        print("[ROUTE] todayddm:upload-test-info", flush=True)
        await update.message.reply_text(
            "아직 업로드 자동화 모드는 연결되지 않았습니다. 현재는 생성/검수 후 수동 업로드 단계입니다."
        )
        return True

    # 6) 전략/성과/일일 요약
    if any(k in msg for k in ["오늘 잘 나올 주제 추천", "쇼츠 전략 추천", "오늘 쇼츠 전략", "오늘 만들 주제 추천"]):
        print("[ROUTE] todayddm:strategy", flush=True)
        cands = run_todayddm_cli_argv(["--mode", "candidates"], timeout=300)
        plan = run_todayddm_cli_argv(["--mode", "channel-plan"], timeout=300)
        summary = (
            "🔥 오늘 쇼츠 전략\n\n"
            "[제작 가능 후보]\n" + trim_message(cands, 1700) + "\n\n"
            "[업로드/채널 계획]\n" + trim_message(plan, 1700)
        )
        for part in split_long_message(summary, limit=3500):
            await update.message.reply_text(part)
        return True

    if any(k in msg_l for k in ["최근 조회수 분석", "성과 분석", "조회수 피드백", "performance 분석"]):
        print("[ROUTE] todayddm:performance-not-implemented", flush=True)
        await update.message.reply_text(
            "성과 분석 모드는 아직 구현되지 않았습니다. 다음 단계로 performance-sync를 추가해야 합니다."
        )
        return True

    if any(k in msg for k in ["오늘 시스템 상태 요약", "오늘 작업 요약", "오늘 실패 원인 요약", "오늘 가장 느린 단계", "오늘 병목 분석"]):
        print("[ROUTE] todayddm:daily-summary", flush=True)
        text = get_todayddm_daily_ops_summary()
        for part in split_long_message(text, limit=3500):
            await update.message.reply_text(part)
        return True

    selection = extract_selection_numbers(user_message)
    if selection and (
        TODAYDDM_WAITING_SELECTION
        or "만들" in user_message
        or "제작" in user_message
        or "영상" in user_message
        or "쇼츠" in user_message
    ):
        print("[ROUTE] todayddm:queue_select_prompt", flush=True)
        keyboard = [
            [InlineKeyboardButton("✅ 큐에 넣기", callback_data=f"queue_confirm:{selection}")],
            [InlineKeyboardButton("❌ 취소", callback_data="make_cancel")],
        ]
        await update.message.reply_text(
            f"{selection}번 영상을 작업 큐에 넣을까요?",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        return True

    if any(
        word in user_message
        for word in [
            "작업 중지",
            "작업중지",
            "전체 작업 중지",
            "전부 종료",
            "전체 종료",
            "렌더링 멈춰",
            "현재 작업 다 꺼",
            "백그라운드 종료",
            "다 꺼",
            "멈춰",
            "중단해",
            "중지",
            "그만",
            "취소해",
        ]
    ):
        print("[ROUTE] system:stop_all", flush=True)
        await update.message.reply_text("🛑 TodayDDM 전체 작업 종료 중...")
        output = stop_all_todayddm_processes()
        TODAYDDM_RENDERING = False
        TODAYDDM_WAITING_SELECTION = False
        await update.message.reply_text(trim_message(output))
        return True

    if any(
        word in user_message
        for word in [
            "로그창",
            "cmd",
            "tail",
            "실시간 로그",
            "로그창 열어",
            "실시간 로그 보여",
        ]
    ):
        print("[ROUTE] system:tail_window", flush=True)
        open_tail_window()
        await update.message.reply_text(
            "🖥️ Windows CMD 실시간 로그창을 열었습니다.\n"
            "원격접속 화면에서 새 창을 확인하세요."
        )
        return True

    if any(
        word in user_message
        for word in [
            "현재 상태 어때",
            "현재 상태",
            "진행상황",
            "렌더 상태",
            "작업 상태 알려줘",
            "작업 상태",
            "어디까지",
            "뭐하는중",
            "뭐 하는 중",
        ]
    ):
        print("[ROUTE] system:work_status", flush=True)
        chat_id = update.effective_chat.id
        if _stale_text_route_skip(context, chat_id):
            return True
        status = get_todayddm_status()
        if _stale_text_route_skip(context, chat_id):
            return True
        await update.message.reply_text("📡 현재 작업 상태\n\n" + trim_message(status))
        return True

    if any(
        word in user_message
        for word in [
            "최근 로그 보여줘",
            "최근 로그",
            "작업 로그",
            "로그 보여줘",
            "로그 보여",
            "로그 확인",
        ]
    ):
        print("[ROUTE] system:log_tail", flush=True)
        chat_id = update.effective_chat.id
        if _stale_text_route_skip(context, chat_id):
            return True
        log = get_todayddm_latest_log_tail()
        if _stale_text_route_skip(context, chat_id):
            return True
        await update.message.reply_text("📜 최근 작업 로그\n\n" + trim_message(log))
        return True

    if any(
        word in user_message
        for word in [
            "완성 영상 보내줘",
            "최신 영상 보내줘",
            "최신 영상",
            "영상 보내",
            "완성 영상",
            "mp4 보내",
        ]
    ):
        print("[ROUTE] system:latest_video", flush=True)
        chat_id = update.effective_chat.id
        if _stale_text_route_skip(context, chat_id):
            return True
        await send_latest_video_to_telegram_message(update.message)
        return True

    if _is_todayddm_status_natural_language(user_message):
        print("[ROUTE] todayddm:status", flush=True)
        chat_id = update.effective_chat.id
        if _stale_text_route_skip(context, chat_id):
            return True
        await update.message.reply_text("상태를 확인하고 있습니다.")
        if _stale_text_route_skip(context, chat_id):
            return True
        output = summarize_todayddm_status()
        if _stale_text_route_skip(context, chat_id):
            return True
        await update.message.reply_text(summarize_todayddm_status())
        return True

    if any(
        word in user_message
        for word in ["트렌드", "쇼츠 후보", "오늘 소재", "영상 소재", "키워드", "아침"]
    ):
        print("[ROUTE] system:trend_menu", flush=True)
        keyboard = [
            [InlineKeyboardButton("🔥 트렌드 수집 시작", callback_data="todayddm_collect")],
            [InlineKeyboardButton("📋 기존 후보 목록 보기", callback_data="todayddm_candidates")],
            [InlineKeyboardButton("❌ 취소", callback_data="make_cancel")],
        ]
        await update.message.reply_text(
            "TodayDDM 트렌드 수집으로 이해했습니다.\n"
            "오늘 트렌드 20개를 수집할까요?",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        return True

    if any(word in user_message for word in ["주식", "종목", "급등주", "관심종목", "stock"]):
        print("[ROUTE] system:stock", flush=True)
        chat_id = update.effective_chat.id
        if _stale_text_route_skip(context, chat_id):
            return True
        output = run_stock_placeholder()
        if _stale_text_route_skip(context, chat_id):
            return True
        await update.message.reply_text(trim_message(output))
        return True

    return False


async def chat_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global TODAYDDM_RENDERING

    if not update.message or not update.message.text:
        return

    if not await guard(update):
        return

    user_message = update.message.text.strip()

    if not user_message:
        return

    chat_id = update.effective_chat.id
    request_id = await next_user_request_id(chat_id)
    context.user_data[TEXT_ROUTE_REQUEST_ID_KEY] = request_id
    context.user_data[TEXT_ROUTE_CHAT_ID_KEY] = chat_id
    print(f"[REQ] chat_id={chat_id} request_id={request_id} text={user_message[:80]}", flush=True)

    try:
        handled = await route_user_message(update, context, user_message)
        if handled:
            return

        if TODAYDDM_RENDERING:
            print("[ROUTE] block:rendering", flush=True)
            await update.message.reply_text(
                "🎬 현재 영상 제작 작업이 진행 중입니다.\n"
                "진행상황이 궁금하면 '현재 상태 어때?'라고 입력하세요.\n"
                "'실시간 로그 보여줘'라고 입력하세요.\n"
                "중지하려면 '작업 중지'라고 입력하세요."
            )
            return

        print(f"[ROUTE] ai:{AI_PROVIDER} message={user_message[:80]}", flush=True)

        answer = await ask_ai_text(user_message)

        if not is_latest_user_request(chat_id, request_id):
            print(f"[STALE] skip ai answer request_id={request_id}", flush=True)
            return

        for part in split_long_message(trim_message(answer)):
            if not is_latest_user_request(chat_id, request_id):
                print(f"[STALE] stop sending split answer request_id={request_id}", flush=True)
                return
            await update.message.reply_text(part)
    finally:
        context.user_data.pop(TEXT_ROUTE_REQUEST_ID_KEY, None)
        context.user_data.pop(TEXT_ROUTE_CHAT_ID_KEY, None)


# =========================================================
# 매일 아침 자동 트렌드 수집
# =========================================================

async def morning_trend_job(context: ContextTypes.DEFAULT_TYPE):
    """Patch #26: OFF 모드 — 단순 push (후보 N개 수집됨 + WebApp 버튼)."""
    if not ALLOWED_CHAT_ID:
        return
    chat_id = int(ALLOWED_CHAT_ID)

    # 1) 시작 알림
    await context.bot.send_message(
        chat_id=chat_id,
        text="🌅 좋은 아침입니다.\n오늘 트렌드 후보를 수집하고 있어요…"
    )

    # 2) 수집 실행 (subprocess)
    try:
        _ = run_todayddm_collect_all()
    except Exception as exc:
        await context.bot.send_message(chat_id=chat_id, text=f"⚠️ 수집 실패: {exc}")
        return

    # 3) 결과 카운트만 추출 (state/todayddm_candidates.json 직접)
    import json as _json
    count = 0
    raw_count = 0
    try:
        p = Path("state/todayddm_candidates.json")
        if p.exists():
            d = _json.loads(p.read_text(encoding="utf-8"))
            cands = d.get("candidates") or []
            count = len(cands)
            raw_count = sum(1 for c in cands if isinstance(c, dict) and c.get("is_raw_source"))
    except Exception:
        pass

    # 4) 단순 push + WebApp 버튼
    web_url = _read_dashboard_url()
    if web_url:
        kb = [[InlineKeyboardButton("🌐 후보 보기 (웹 대시보드)", web_app=WebAppInfo(url=web_url))]]
    else:
        kb = [[InlineKeyboardButton("🌐 URL 보기", callback_data="dashboard_url")]]
    body = f"🌅 오늘 트렌드 후보 {count}개 수집 완료" + (f" (GPT {count-raw_count} + RAW {raw_count})" if raw_count else "")
    body += "\n\n웹 대시보드에서 카드로 비교·제작·미리보기 가능합니다."
    await context.bot.send_message(
        chat_id=chat_id, text=body, reply_markup=InlineKeyboardMarkup(kb)
    )


# =========================================================
# Main
# =========================================================

async def _bot_post_init(app):
    """Patch #28/#29: startup 시 대화창 메뉴 버튼 = WebApp(token), 슬래시 자동완성 제거."""
    from telegram import MenuButtonWebApp, MenuButtonDefault, BotCommand

    # 토큰 박힌 URL — 미니앱이 자동으로 인증 통과
    web_url = _dashboard_url_with_token()
    try:
        await app.bot.set_my_commands([])
    except Exception as exc:
        print(f"[setup] set_my_commands failed: {exc}", flush=True)

    if web_url and web_url.startswith("https://"):
        try:
            await app.bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="🌐 대시보드", web_app=WebAppInfo(url=web_url))
            )
            if ALLOWED_CHAT_ID:
                await app.bot.set_chat_menu_button(
                    chat_id=int(ALLOWED_CHAT_ID),
                    menu_button=MenuButtonWebApp(text="🌐 대시보드", web_app=WebAppInfo(url=web_url)),
                )
            # 보안상 URL 자체는 print 시 token 일부 마스킹
            print(f"[setup] menu button → WebApp {web_url.split('?')[0]}?token=***", flush=True)
        except Exception as exc:
            print(f"[setup] set_chat_menu_button failed: {exc}", flush=True)
    else:
        try:
            await app.bot.set_chat_menu_button(menu_button=MenuButtonDefault())
        except Exception:
            pass
        print(f"[setup] no external https URL — menu button = default", flush=True)


def main():
    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .post_init(_bot_post_init)
        .build()
    )

    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT, chat_handler))

    if app.job_queue:
        app.job_queue.run_daily(
            morning_trend_job,
            time=dt_time(hour=8, minute=30, tzinfo=ZoneInfo("Asia/Seoul")),
            name="morning_todayddm_trend_collect",
        )

    print("TodayDDM Telegram bot running.")
    print("Morning job registered: Asia/Seoul 08:30")
    app.run_polling()


if __name__ == "__main__":
    main()
