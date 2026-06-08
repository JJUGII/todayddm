#!/usr/bin/env python3
"""Patch copied telegram_openclaw_bot.py into standalone todayddm_telegram_bot.py."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "todayddm_telegram_bot.py"
text = BOT.read_text(encoding="utf-8")

OLD_BASE = "~/openclaw_automations/todayddm"
TD = '${TODAYDDM_DIR}'

replacements = [
    ("OpenClaw / Telegram", "TodayDDM Telegram"),
    ("Telegram OpenClaw multi automation controller running.", "TodayDDM Telegram bot running."),
    (OLD_BASE, TD),
    ("bash ~/openclaw_automations/jobs/todayddm_collect.sh", f"cd {TD} && {TD}/venv311/bin/python todayddm_cli.py --mode collect"),
    ("bash ~/openclaw_automations/jobs/todayddm_make.sh", f"cd {TD} && {TD}/venv311/bin/python todayddm_cli.py --mode make-queue --select"),
    ("bash ~/openclaw_automations/jobs/stock_morning_report.sh", f"cd {TD} && {TD}/venv311/bin/python todayddm_cli.py --mode morning-render-report"),
    ("~/openclaw_automations/jobs/tail_todayddm_log.sh", f"tail -f {TD}/logs/make_*.log"),
    ('TODAYDDM_DIR = "~/openclaw_automations/todayddm"', ""),
    ("🦞 OpenClaw 상태", "📡 TodayDDM 상태"),
    ("OpenClaw 상태를 확인하고 있습니다.", "TodayDDM 상태를 확인하고 있습니다."),
    ("[ROUTE] openclaw:status", "[ROUTE] todayddm:status"),
]

for old, new in replacements:
    text = text.replace(old, new)

# path bootstrap after _TELEGRAM_BOT_ROOT
path_block = '''
_PROJECT_ROOT = Path(__file__).resolve().parent
TODAYDDM_DIR_PATH = Path(os.getenv("TODAYDDM_DIR", str(_PROJECT_ROOT))).expanduser().resolve()
TODAYDDM_DIR = str(TODAYDDM_DIR_PATH)
_py = Path(os.getenv("TODAYDDM_PYTHON", str(TODAYDDM_DIR_PATH / "venv311" / "bin" / "python"))).expanduser()
if not _py.is_file():
    _alt = TODAYDDM_DIR_PATH / "venv" / "bin" / "python"
    _py = _alt if _alt.is_file() else _py
TODAYDDM_PYTHON = str(_py)
'''
if "_PROJECT_ROOT = Path(__file__)" not in text:
    text = text.replace(
        "_TELEGRAM_BOT_ROOT = Path(__file__).resolve().parent\n",
        "_TELEGRAM_BOT_ROOT = Path(__file__).resolve().parent\n" + path_block,
    )

text = re.sub(
    r"TODAYDDM_CLI = \"todayddm_cli\.py\"\n"
    r"# TodayDDM venv Python.*?\n"
    r"TODAYDDM_PYTHON = os\.getenv\(\"TODAYDDM_PYTHON\".*?\n",
    'TODAYDDM_CLI = "todayddm_cli.py"\n',
    text,
    count=1,
)

# run_wsl
run_shell_fn = '''def run_shell(command: str, timeout: int = 300, *, cwd: Optional[str] = None) -> str:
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
        output += "\\n[오류/경고]\\n" + result.stderr
    return output.strip()


def run_wsl(command: str, timeout: int = 300) -> str:
    return run_shell(command, timeout=timeout)


'''
text = re.sub(
    r"def run_wsl\(command: str, timeout: int = 300\) -> str:.*?return output\.strip\(\)\n\n\n",
    run_shell_fn,
    text,
    count=1,
    flags=re.S,
)

# run_todayddm_cli_argv
run_cli_fn = '''def run_todayddm_cli_argv(argv: list[str], timeout: int = 60 * 60) -> str:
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
        output += "\\n[오류/경고]\\n" + result.stderr
    if result.returncode != 0 and not output.strip():
        output = f"CLI exit code {result.returncode}"
    return output.strip()


'''
text = re.sub(
    r"def run_todayddm_cli_argv\(argv: list\[str\], timeout: int = 60 \* 60\) -> str:.*?return run_wsl\(command, timeout=timeout\)\n\n\n",
    run_cli_fn,
    text,
    count=1,
    flags=re.S,
)

# collect/make use CLI directly
text = re.sub(
    r"def run_todayddm_collect\(\) -> str:\n    return run_wsl\(\n        \"cd \$\{TODAYDDM_DIR\} && \$\{TODAYDDM_DIR\}/venv311/bin/python todayddm_cli\.py --mode collect\",\n        timeout=60 \* 60,\n    \)",
    "def run_todayddm_collect() -> str:\n    return run_todayddm_cli_argv([\"--mode\", \"collect\"], timeout=60 * 60)",
    text,
)
text = re.sub(
    r"def run_todayddm_make\(selection: str\) -> str:\n    safe_selection = re\.sub\(r\"\[\^0-9,\]\", \"\", selection\)\n\n    if not safe_selection:\n        return \"선택 번호가 없습니다\. 예: 1,3,7\"\n\n    return run_wsl\(\n        f\"cd \$\{TODAYDDM_DIR\} && \$\{TODAYDDM_DIR\}/venv311/bin/python todayddm_cli\.py --mode make-queue --select \{shlex\.quote\(safe_selection\)\}\",\n        timeout=60,\n    \)",
    "def run_todayddm_make(selection: str) -> str:\n    safe_selection = re.sub(r\"[^0-9,]\", \"\", selection)\n    if not safe_selection:\n        return \"선택 번호가 없습니다. 예: 1,3,7\"\n    return run_todayddm_cli_argv([\"--mode\", \"make-queue\", \"--select\", safe_selection], timeout=60)",
    text,
)

# natural commands import
if "from telegram_natural_commands import" not in text:
    text = text.replace(
        "def match_todayddm_cli_argv(user_message: str):\n    return _fallback_match_todayddm_cli_argv(user_message)\n",
        "try:\n    from telegram_natural_commands import match_todayddm_cli_argv as _nc_match_argv\nexcept Exception:\n    _nc_match_argv = None\n\n\n"
        "def match_todayddm_cli_argv(user_message: str):\n"
        "    if _nc_match_argv:\n"
        "        argv = _nc_match_argv(user_message)\n"
        "        if argv:\n"
        "            return argv\n"
        "    return _fallback_match_todayddm_cli_argv(user_message)\n",
    )

# remove openclaw ask + status
text = re.sub(
    r"def run_openclaw_status\(\) -> str:.*?return run_wsl\(\n        \"cd ~/openclaw && \./scripts/openclaw_message\.sh status\",\n        timeout=120,\n    \)\n\n\n",
    "",
    text,
    flags=re.S,
)
text = re.sub(
    r"def ask_openclaw_text\(user_message: str, timeout: int = 300\) -> str:.*?return run_wsl\(\n        f\"cd ~/openclaw && \./scripts/openclaw_message\.sh \{quoted\}\",\n        timeout=timeout,\n    \)\n\n\n",
    "",
    text,
    flags=re.S,
)

# ask_ai_text without openclaw
text = re.sub(
    r"    if AI_PROVIDER == \"openclaw\":\n        return ask_openclaw_text\(user_message\)\n\n",
    "",
    text,
)
text = re.sub(
    r"        fallback = ask_openclaw_text\(user_message\)\n        return \(\n            \"⚠️ OpenAI API와 ChatGPT 웹이 모두 실패하여 OpenClaw 경로로 답변합니다\.\\n\\n\"\n            f\"\[OpenAI\]\\n\{trim_message\(api_ans, 800\)\}\\n\\n\"\n            f\"\[웹\]\\n\{trim_message\(web_answer, 800\)\}\\n\\n\"\n            f\"\[OpenClaw\]\\n\{fallback\}\"\n        \)\n",
    "        return (\n            \"⚠️ OpenAI API와 ChatGPT 웹 모두 사용할 수 없습니다.\\n\\n\"\n            f\"[OpenAI]\\n{trim_message(api_ans, 800)}\\n\\n\"\n            f\"[웹]\\n{trim_message(web_answer, 800)}\"\n        )\n",
    text,
)

# summarize_status -> todayddm
summarize_new = '''def summarize_todayddm_status() -> str:
    text = "📡 TodayDDM 상태 요약\\n\\n"
    status = get_todayddm_status()
    text += trim_message(status, 2000)
    text += "\\n\\nTodayDDM 자연어 명령 예시:\\n"
    text += "오늘 트렌드 수집해줘\\n"
    text += "후보 다시 보여줘\\n"
    text += "1번 상세보기\\n"
    text += "1,3번 만들어줘\\n"
    text += "작업 큐 보여줘\\n"
    text += "현재 상태 어때?\\n"
    return text


'''
text = re.sub(
    r"def summarize_status\(output: str\) -> str:.*?return text\n\n\n",
    summarize_new,
    text,
    count=1,
    flags=re.S,
)

text = text.replace("summarize_status(output)", "summarize_todayddm_status()")
text = text.replace("output = run_openclaw_status()", "output = summarize_todayddm_status()")
text = text.replace(
    "async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):\n    if not await guard(update):\n        return\n\n    chat_id = update.effective_chat.id\n    if _stale_text_route_skip(context, chat_id):\n        return\n\n    await update.message.reply_text(\"TodayDDM 상태를 확인하고 있습니다.\")\n\n    if _stale_text_route_skip(context, chat_id):\n        return\n\n    output = summarize_todayddm_status()\n\n    if _stale_text_route_skip(context, chat_id):\n        return\n\n    await update.message.reply_text(summarize_todayddm_status())",
    "async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):\n    if not await guard(update):\n        return\n\n    chat_id = update.effective_chat.id\n    if _stale_text_route_skip(context, chat_id):\n        return\n\n    await update.message.reply_text(summarize_todayddm_status())",
)

# openclaw status natural language -> todayddm status
text = re.sub(
    r"def _is_openclaw_status_natural_language\(user_message: str\) -> bool:.*?return False\n\n\n",
    "def _is_todayddm_status_natural_language(user_message: str) -> bool:\n    t = (user_message or \"\").strip()\n    tl = t.lower()\n    if \"todayddm\" in tl and \"상태\" in t:\n        return True\n    if t in (\"상태\", \"현재 상태\", \"봇 상태\"):\n        return True\n    return False\n\n\n",
    text,
    flags=re.S,
)
text = text.replace("_is_openclaw_status_natural_language", "_is_todayddm_status_natural_language")
text = text.replace('callback_data="status"', 'callback_data="todayddm_bot_status"')

# load_dotenv from project root
text = text.replace(
    "load_dotenv()\n",
    "load_dotenv(_TELEGRAM_BOT_ROOT / \".env\")\n",
    1,
)
# fix order - load_dotenv uses _TELEGRAM_BOT_ROOT before defined
text = text.replace(
    "load_dotenv(_TELEGRAM_BOT_ROOT / \".env\")\n\n# ---------------------------------------------------------------------------\n# .env 예시",
    "load_dotenv(Path(__file__).resolve().parent / \".env\")\n\n# ---------------------------------------------------------------------------\n# .env 예시",
)

# mac tail log message
text = text.replace(
    "🖥️ Windows CMD 실시간 로그창을 열었습니다.\\n\"\n        \"원격접속 화면에서 새 창을 확인하세요.\"",
    "🖥️ 로그 tail 안내:\\n\"\n        f\"터미널에서: tail -f {TODAYDDM_DIR}/logs/make_*.log\"",
)

text = text.replace(
    "Windows에서 자세히 보려면 '실시간 로그 보여줘'라고 입력하세요.\\n\"",
    "'실시간 로그 보여줘'라고 입력하세요.\\n\"",
)

BOT.write_text(text, encoding="utf-8")
print(f"Patched {BOT} ({len(text.splitlines())} lines)")
