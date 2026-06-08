# -*- coding: utf-8 -*-
"""
Pexels API 기반 세로형 B-roll 수집.

환경 변수:
  PEXELS_API_KEY (필수)
  LOCAL_STOCK_DIR (기본: todayddm_stock)
  LOCAL_BROLL_INDEX_PATH (기본: LOCAL_STOCK_DIR/broll_index.json)
  BROLL_COLLECT_KEYWORDS — 쉼표로 구분된 기본 키워드
  BROLL_COLLECT_MIN_QUALITY — 거절 임계 (0–100, 기본 52)
  BROLL_COLLECT_PER_KEYWORD — 키워드당 최대 신규 다운로드 (기본 8)
  BROLL_COLLECT_MAX_FILE_SIZE_MB — 단일 파일 최대 바이트(기본 코드 상수 MAX_FILE_SIZE_MB=40, 0=무제한)
  BROLL_HTTP_RETRY_TOTAL — GET/HEAD 재시도 횟수(기본 3, 0이면 urllib3 재시도 비활성)
  BROLL_DOWNLOAD_CONNECT_TIMEOUT — 연결 타임아웃 초(기본 15)
  BROLL_DOWNLOAD_READ_TIMEOUT — 스트림 읽기 타임아웃 초(기본 180)
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# todayddm 루트를 path에 추가 (todayddm_stock에서 실행해도 common import 가능)
_TODAYDDM_ROOT = Path(__file__).resolve().parent.parent
if str(_TODAYDDM_ROOT) not in sys.path:
    sys.path.insert(0, str(_TODAYDDM_ROOT))

from broll_indexer import is_macos_metadata_file  # noqa: E402
from common import (  # noqa: E402
    clean_text,
    ffprobe_duration,
    ffprobe_video_size,
    load_json,
    run_subprocess,
    save_json,
    slugify,
)

logger = logging.getLogger(__name__)

PEXELS_VIDEO_SEARCH = "https://api.pexels.com/videos/search"
DEFAULT_PREVIEW_SECONDS = 3.0
DEFAULT_MIN_QUALITY = 52
DEFAULT_PER_KEYWORD = 8
# 코드 기본값(환경 변수 BROLL_COLLECT_MAX_FILE_SIZE_MB 미설정 시 사용). 0 = 무제한.
MAX_FILE_SIZE_MB = 40
DEFAULT_HTTP_RETRY = 3
DEFAULT_CONNECT_TIMEOUT = 15.0
DEFAULT_READ_TIMEOUT = 180.0
PROGRESS_LOG_INTERVAL_SEC = 2.0
PROGRESS_LOG_EVERY_BYTES = 5 * 1024 * 1024


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return float(str(raw).strip())
    except ValueError:
        return default


def _unlink_quiet(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError as exc:
        logger.debug("삭제 실패(무시): %s — %s", path, exc)


def _cleanup_raw_part_files(raw_dir: Path) -> int:
    """시작 시 raw 디렉터리의 미완료 .part 파일 제거. 삭제한 개수 반환."""
    n = 0
    try:
        raw_dir.mkdir(parents=True, exist_ok=True)
        for p in raw_dir.glob("*.part"):
            try:
                if p.is_file():
                    p.unlink()
                    n += 1
                    logger.info("startup cleanup: 제거 %s", p.name)
            except OSError as exc:
                logger.warning("startup cleanup 실패 %s: %s", p, exc)
    except OSError as exc:
        logger.warning("startup cleanup glob 실패: %s", exc)
    return n


def _mb_str(num_bytes: int) -> str:
    if num_bytes < 0:
        return "?"
    mb = num_bytes / (1024 * 1024)
    return f"{mb:.1f}MB"


def _build_requests_session() -> requests.Session:
    """재시도·백오프가 있는 Session (GET/HEAD). 429는 재시도하지 않음."""
    s = requests.Session()
    retry_total = max(0, _env_int("BROLL_HTTP_RETRY_TOTAL", DEFAULT_HTTP_RETRY))
    if retry_total > 0:
        retry = Retry(
            total=retry_total,
            backoff_factor=0.8,
            status_forcelist=(500, 502, 503, 504),
            allowed_methods=frozenset(["GET", "HEAD"]),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
    return s


def _stock_paths() -> Tuple[Path, Path, Path, Path, Path]:
    stock = Path(
        os.getenv("LOCAL_STOCK_DIR", "todayddm_stock").strip().strip('"').strip("'")
    ).resolve()
    raw_dir = stock / "raw"
    rejected_dir = stock / "rejected"
    previews_dir = stock / "previews"
    index_path = Path(
        os.getenv("LOCAL_BROLL_INDEX_PATH", str(stock / "broll_index.json"))
        .strip()
        .strip('"')
        .strip("'")
    ).resolve()
    return stock, raw_dir, rejected_dir, previews_dir, index_path


def _ensure_dirs(*dirs: Path) -> None:
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)


def _load_dotenv() -> None:
    env_path = _TODAYDDM_ROOT / ".env"
    if env_path.exists():
        load_dotenv(env_path)
    else:
        load_dotenv()


def _pexels_headers() -> Dict[str, str]:
    key = (os.getenv("PEXELS_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("PEXELS_API_KEY 가 설정되지 않았습니다 (.env 확인).")
    return {"Authorization": key}


def _api_timeout() -> Tuple[float, float]:
    return (
        _env_float("BROLL_DOWNLOAD_CONNECT_TIMEOUT", DEFAULT_CONNECT_TIMEOUT),
        _env_float("BROLL_DOWNLOAD_READ_TIMEOUT", 60.0),
    )


def _search_pexels_videos(
    session: requests.Session,
    *,
    query: str,
    per_page: int,
    page: int,
) -> Dict[str, Any]:
    params = {
        "query": query,
        "orientation": "portrait",
        "per_page": str(min(80, max(1, per_page))),
        "page": str(max(1, page)),
    }
    connect, read = _api_timeout()
    resp = session.get(PEXELS_VIDEO_SEARCH, params=params, timeout=(connect, read))
    if resp.status_code == 429:
        raise RuntimeError("Pexels API rate limit (429). 잠시 후 다시 시도하세요.")
    resp.raise_for_status()
    return resp.json()


def _pick_best_mp4_link(video: Dict[str, Any]) -> Tuple[str, int, int]:
    """세로형에 맞는 video_files 항목 하나 선택 (가능한 한 고해상도)."""
    files = video.get("video_files") or []
    candidates: List[Tuple[int, int, int, str]] = []
    for f in files:
        if str(f.get("file_type", "")).lower() != "video/mp4":
            continue
        link = str(f.get("link") or "").strip()
        if not link:
            continue
        try:
            w = int(f.get("width") or 0)
            h = int(f.get("height") or 0)
        except (TypeError, ValueError):
            w, h = 0, 0
        quality_rank = {"uhd": 4, "hd": 3, "sd": 2, "hls": 1}.get(str(f.get("quality") or "").lower(), 0)
        area = w * h
        candidates.append((quality_rank, area, h, link))
    if not candidates:
        raise RuntimeError("다운로드 가능한 MP4 링크가 없습니다.")
    candidates.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    _, _, h, link = candidates[0]
    # width/height는 목록의 첫 후보 기준으로 다시 찾기
    for f in files:
        if str(f.get("link", "")).strip() == link:
            return link, int(f.get("width") or 0), int(f.get("height") or 0)
    return link, 0, 0


def _remote_content_length(session: requests.Session, url: str) -> int:
    """HEAD로 Content-Length 조회. 실패 시 0."""
    connect = _env_float("BROLL_DOWNLOAD_CONNECT_TIMEOUT", DEFAULT_CONNECT_TIMEOUT)
    try:
        h = session.head(url, allow_redirects=True, timeout=(connect, 30.0))
        if h.status_code >= 400:
            return 0
        cl = h.headers.get("Content-Length")
        if cl is not None:
            try:
                v = int(str(cl).strip())
                if v > 0:
                    return v
            except ValueError:
                pass
    except requests.RequestException:
        return 0
    return 0


def _download_file(
    session: requests.Session,
    url: str,
    dest: Path,
    *,
    max_bytes: Optional[int],
    log_prefix: str = "",
) -> None:
    """
    임시 .part 에 스트리밍 저장 후 os.replace 로 원자적 교체.
    실패·KeyboardInterrupt 시 .part 삭제.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    _unlink_quiet(tmp)

    connect = _env_float("BROLL_DOWNLOAD_CONNECT_TIMEOUT", DEFAULT_CONNECT_TIMEOUT)
    read_to = _env_float("BROLL_DOWNLOAD_READ_TIMEOUT", DEFAULT_READ_TIMEOUT)
    timeout = (connect, read_to)

    expected = _remote_content_length(session, url)
    if max_bytes is not None and expected > max_bytes:
        raise RuntimeError(
            f"원격 용량 초과 스킵: Content-Length {_mb_str(expected)} > limit {_mb_str(max_bytes)}"
        )

    written = 0
    last_written_at_log = -1

    try:
        with session.get(url, stream=True, timeout=timeout) as r:
            r.raise_for_status()
            cl_hdr = r.headers.get("Content-Length")
            total = 0
            if cl_hdr is not None:
                try:
                    total = int(str(cl_hdr).strip())
                except ValueError:
                    total = 0
            if total <= 0:
                total = expected
            if max_bytes is not None and total > max_bytes:
                raise RuntimeError(
                    f"원격 용량 초과 스킵: {_mb_str(total)} > limit {_mb_str(max_bytes)}"
                )

            last_log = time.monotonic()
            with open(tmp, "wb") as fh:
                for chunk in r.iter_content(chunk_size=256 * 1024):
                    if chunk:
                        fh.write(chunk)
                        written += len(chunk)
                        if max_bytes is not None and written > max_bytes:
                            raise RuntimeError(
                                f"다운로드 중 용량 초과: {_mb_str(written)} > limit {_mb_str(max_bytes)}"
                            )
                    now = time.monotonic()
                    if written - last_written_at_log >= PROGRESS_LOG_EVERY_BYTES or (
                        now - last_log >= PROGRESS_LOG_INTERVAL_SEC and written > 0
                    ):
                        last_log = now
                        last_written_at_log = written
                        if total > 0:
                            logger.info(
                                "%s다운로드 진행 [%s / %s]",
                                log_prefix,
                                _mb_str(written),
                                _mb_str(total),
                            )
                        else:
                            logger.info("%s다운로드 진행 [%s / ?]", log_prefix, _mb_str(written))

                try:
                    fh.flush()
                    os.fsync(fh.fileno())
                except (OSError, AttributeError, ValueError):
                    pass

        os.replace(str(tmp), str(dest))
        if written > 0:
            if total > 0:
                logger.info("%s다운로드 완료 [%s / %s]", log_prefix, _mb_str(written), _mb_str(total))
            else:
                logger.info("%s다운로드 완료 [%s]", log_prefix, _mb_str(written))
    except KeyboardInterrupt:
        _unlink_quiet(tmp)
        logger.warning("%s다운로드 사용자 중단(Ctrl+C), .part 정리: %s", log_prefix, tmp.name)
        raise
    except Exception:
        _unlink_quiet(tmp)
        raise


def _ffprobe_meta(path: Path) -> Tuple[int, int, float]:
    try:
        w, h = ffprobe_video_size(path)
        d = float(ffprobe_duration(path))
        return w, h, d
    except Exception as exc:
        logger.warning("ffprobe 실패 %s: %s", path, exc)
        return 0, 0, 0.0


def _compute_quality_score(
    width: int,
    height: int,
    duration: float,
    *,
    api_height: int,
    api_width: int,
) -> Tuple[int, Dict[str, float]]:
    """
    0–100 점수. 가중:
      - 세로형 (height >= width, 비율)
      - 해상도 (짧은 변 기준, 세로 숏츠 1080+ 선호)
      - 길이 (숏츠에 쓰기 좋은 구간)
      - 9:16 근접도 등 숏츠 적합성
    """
    parts: Dict[str, float] = {}
    # 1) Orientation (max 28)
    if height <= 0 or width <= 0:
        orient = 0.0
    elif height > width:
        ratio = height / max(width, 1)
        orient = min(28.0, 18.0 + min(10.0, (ratio - 1.0) * 6.0))
    elif height == width:
        orient = 8.0
    else:
        orient = 0.0
    parts["orientation"] = round(orient, 2)

    # 2) Resolution (max 30) — 세로 기준 height
    short_side = min(width, height) if width and height else 0
    long_side = max(width, height) if width and height else 0
    if long_side >= 1920 and short_side >= 1080:
        rez = 30.0
    elif long_side >= 1280 and short_side >= 720:
        rez = 22.0
    elif long_side >= 960:
        rez = 14.0
    elif long_side >= 540:
        rez = 8.0
    else:
        rez = 3.0
    parts["resolution"] = round(rez, 2)

    # 3) Duration (max 24) — 3~20초 피크
    if duration <= 0:
        dur_score = 0.0
    elif duration < 1.5:
        dur_score = 4.0
    elif duration < 3.0:
        dur_score = 10.0 + (duration - 1.5) * 4.0
    elif duration <= 22.0:
        dur_score = 24.0
    elif duration <= 45.0:
        dur_score = 18.0
    elif duration <= 90.0:
        dur_score = 12.0
    else:
        dur_score = 6.0
    parts["duration"] = round(min(24.0, dur_score), 2)

    # 4) Shorts fit — 9:16 근접 (max 18)
    if width > 0 and height > 0:
        ar = height / width
        target = 16 / 9  # 세로면 height/width ≈ 16/9
        diff = abs(ar - target)
        if diff < 0.02:
            shorts = 18.0
        elif diff < 0.08:
            shorts = 14.0
        elif diff < 0.15:
            shorts = 10.0
        else:
            shorts = max(0.0, 8.0 - diff * 25.0)
    else:
        shorts = 0.0
    parts["shorts_fit"] = round(shorts, 2)

    total = int(round(sum(parts.values())))
    total = max(0, min(100, total))
    return total, parts


def _make_preview_ffmpeg(src: Path, dest: Path, seconds: float = DEFAULT_PREVIEW_SECONDS) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part.mp4")
    _unlink_quiet(tmp)
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(src),
        "-t",
        f"{max(0.1, seconds):.2f}",
        "-an",
        "-vf",
        "scale=-2:720",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(tmp),
    ]
    try:
        proc = run_subprocess(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"ffmpeg preview 실패: {err}")
        os.replace(str(tmp), str(dest))
    except KeyboardInterrupt:
        _unlink_quiet(tmp)
        raise
    except Exception:
        _unlink_quiet(tmp)
        raise


def _existing_pexels_ids(items: List[Dict[str, Any]]) -> Set[str]:
    out: Set[str] = set()
    for it in items:
        if str(it.get("provider") or "").lower() != "pexels":
            continue
        pid = str(it.get("id") or "").strip()
        if pid:
            out.add(pid)
    return out


def _local_raw_exists_for_pexels_id(vid: str, raw_dir: Path, rejected_dir: Path) -> bool:
    """인덱스 없이도 동일 id 파일이 raw/rejected 에 있으면 재다운로드 방지."""
    pat = f"pexels_{vid}_*.mp4"
    try:
        if any(p for p in raw_dir.glob(pat) if not is_macos_metadata_file(p)):
            return True
        if any(p for p in rejected_dir.glob(pat) if not is_macos_metadata_file(p)):
            return True
    except OSError as exc:
        logger.debug("glob 스킵: %s", exc)
    return False


def _load_index_envelope(index_path: Path) -> Dict[str, Any]:
    data = load_json(index_path)
    if not data or not isinstance(data, dict):
        return {
            "created_at": "",
            "local_stock_dir": "",
            "items": [],
            "count": 0,
            "note": "broll_index (collect_broll + indexer 호환)",
        }
    items = data.get("items")
    if not isinstance(items, list):
        data["items"] = []
    return data


def _save_index_envelope(index_path: Path, stock_dir: Path, items: List[Dict[str, Any]], note: str) -> None:
    clean_items = [
        x for x in items
        if not is_macos_metadata_file(Path(str(x.get("local_path") or x.get("path") or "")))
    ]
    payload = {
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "local_stock_dir": str(stock_dir),
        "items": clean_items,
        "count": len(clean_items),
        "note": note,
        "collect_stats": {
            "skipped_appledouble_rows": len(items) - len(clean_items),
        },
    }
    save_json(index_path, payload)


_BROLL_INDEX_PRESERVE_KEYS = (
    "asset_stat_sig",
    "visual_tags",
    "emotion_tags",
    "motion_tags",
    "broll_visual_content",
    "retagged_at",
    "source_keyword",
    "broll_frame_tags",
    "broll_visual_tags",
    "broll_emotion_tags",
    "broll_motion_tags",
    "basic_analysis",
    "scene_motion",
    "scene_brightness",
    "recommended_use",
)


def _merge_collect_broll_row(old: Optional[Dict[str, Any]], new: Dict[str, Any]) -> Dict[str, Any]:
    """collect가 인덱스를 갱신할 때 broll-retag·분석 필드 유지."""
    out = dict(new)
    if not old:
        return out
    for k in _BROLL_INDEX_PRESERVE_KEYS:
        if k in old and old[k] is not None:
            out[k] = old[k]
    return out


def _tags_from_pexels_video(video: Dict[str, Any], keyword: str) -> List[str]:
    tags: List[str] = []
    for t in video.get("tags") or []:
        if isinstance(t, dict):
            tid = str(t.get("title") or t.get("name") or "").strip()
            if tid:
                tags.append(tid)
        elif isinstance(t, str) and t.strip():
            tags.append(t.strip())
    kw = keyword.strip()
    if kw and kw not in tags:
        tags.insert(0, kw)
    # 중복 제거 순서 유지
    seen: Set[str] = set()
    uniq: List[str] = []
    for x in tags:
        low = x.lower()
        if low not in seen:
            seen.add(low)
            uniq.append(x)
    return uniq[:40]


def _max_download_bytes() -> Optional[int]:
    mb = _env_int("BROLL_COLLECT_MAX_FILE_SIZE_MB", MAX_FILE_SIZE_MB)
    if mb <= 0:
        return None
    return mb * 1024 * 1024


def collect_keyword(
    *,
    keyword: str,
    session: requests.Session,
    raw_dir: Path,
    rejected_dir: Path,
    previews_dir: Path,
    index_path: Path,
    stock_dir: Path,
    max_new: int,
    min_quality: int,
    existing_ids: Set[str],
    max_file_bytes: Optional[int],
) -> Tuple[int, Set[str]]:
    """
    키워드당 최대 max_new 건까지 신규 다운로드.
    existing_ids 는 호출 전후 갱신용으로 in-out 처럼 사용 (반환값으로 새 id 합집합).
    """
    slug_kw = slugify(keyword, max_len=32)
    saved_ok = 0
    new_ids: Set[str] = set(existing_ids)

    page = 1
    while saved_ok < max_new:
        try:
            payload = _search_pexels_videos(session, query=keyword, per_page=15, page=page)
        except requests.RequestException as exc:
            logger.error("Pexels 검색 실패 keyword=%r page=%s: %s", keyword, page, exc)
            break
        videos = payload.get("videos") or []
        if not videos:
            logger.info("키워드 %r: 더 이상 결과 없음 (page=%s)", keyword, page)
            break
        for video in videos:
            if saved_ok >= max_new:
                break
            try:
                vid = str(int(video.get("id")))
            except (TypeError, ValueError):
                logger.warning("비디오 id 파싱 실패: %s", video.get("id"))
                continue
            if vid in new_ids:
                logger.debug("스킵(중복 id): %s", vid)
                continue
            if _local_raw_exists_for_pexels_id(vid, raw_dir, rejected_dir):
                logger.info("스킵(로컬에 이미 pexels_%s_* 파일 존재)", vid)
                new_ids.add(vid)
                continue
            raw_name = f"pexels_{vid}_{slug_kw}.mp4"
            raw_path = raw_dir / raw_name
            preview_name = f"pexels_{vid}_{slug_kw}_preview.mp4"
            preview_path = previews_dir / preview_name

            try:
                link, api_w, api_h = _pick_best_mp4_link(video)
            except Exception as exc:
                logger.warning("링크 선택 실패 id=%s: %s", vid, exc)
                continue

            if raw_path.exists():
                logger.info("로컬 파일 이미 있음, 메타만 동기화 시도: %s", raw_path)
            else:
                try:
                    logger.info("다운로드 시작 id=%s keyword=%r", vid, keyword)
                    _download_file(
                        session,
                        link,
                        raw_path,
                        max_bytes=max_file_bytes,
                        log_prefix=f"[pexels {vid}] ",
                    )
                except KeyboardInterrupt:
                    raise
                except RuntimeError as exc:
                    # 용량 초과 스킵 등
                    logger.info("다운로드 스킵 id=%s: %s", vid, exc)
                    new_ids.add(vid)
                    continue
                except requests.RequestException as exc:
                    logger.error("다운로드 네트워크 오류 id=%s: %s", vid, exc)
                    new_ids.add(vid)
                    continue
                except Exception as exc:
                    logger.error("다운로드 실패 id=%s: %s", vid, exc)
                    new_ids.add(vid)
                    continue

            w, h, duration = _ffprobe_meta(raw_path)
            if w <= 0 or h <= 0 or duration <= 0:
                logger.warning("ffprobe 메타 불충분 → raw 파일 삭제: %s", raw_path)
                _unlink_quiet(raw_path)
                new_ids.add(vid)
                continue

            score, score_parts = _compute_quality_score(w, h, duration, api_height=api_h, api_width=api_w)
            tags = _tags_from_pexels_video(video, keyword)
            created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            orientation = "vertical" if h >= w else "horizontal"

            item: Dict[str, Any] = {
                "id": vid,
                "provider": "pexels",
                "keyword": keyword.strip(),
                "local_path": str(raw_path),
                "preview_path": str(preview_path),
                "width": w,
                "height": h,
                "duration": round(duration, 3),
                "orientation": orientation,
                "quality_score": score,
                "quality_breakdown": score_parts,
                "tags": tags,
                "created_at": created,
                # indexer / 렌더링 호환 필드
                "path": str(raw_path),
                "source": "pexels_collect",
                "source_group": "local_stock",
                "asset_type": "video",
                "title": f"{keyword} pexels {vid}",
                "query": " ".join([keyword] + tags[:12]),
            }

            if score < min_quality:
                logger.info(
                    "품질 미달 (%s < %s) → rejected: %s",
                    score,
                    min_quality,
                    raw_path.name,
                )
                try:
                    dest = rejected_dir / raw_path.name
                    if raw_path.exists():
                        shutil.move(str(raw_path), str(dest))
                except OSError as exc:
                    logger.error("rejected 이동 실패: %s", exc)
                new_ids.add(vid)
                continue

            try:
                if preview_path.exists():
                    preview_path.unlink()
                _make_preview_ffmpeg(raw_path, preview_path)
            except Exception as exc:
                logger.error("프리뷰 생성 실패 id=%s: %s", vid, exc)
                # 프리뷰 실패 시에도 원본은 유지할지 — 운영상 원본 유지
                item["preview_error"] = str(exc)

            env = _load_index_envelope(index_path)
            items: List[Dict[str, Any]] = list(env.get("items") or [])
            prev_row: Optional[Dict[str, Any]] = None
            for x in items:
                if str(x.get("id")) == vid and str(x.get("provider")).lower() == "pexels":
                    prev_row = dict(x)
                    break
            # 동일 pexels id 기존 항목 제거 후 맨 뒤에 추가
            items = [x for x in items if str(x.get("id")) != vid or str(x.get("provider")).lower() != "pexels"]
            items.append(_merge_collect_broll_row(prev_row, item))
            _save_index_envelope(
                index_path,
                stock_dir,
                items,
                note="pexels_collect 병합; keyword/tag 검색·랜덤 선택용 id·tags·keyword 유지",
            )
            new_ids.add(vid)
            saved_ok += 1
            logger.info("완료 id=%s score=%s preview=%s", vid, score, preview_path.name)

        if saved_ok >= max_new:
            break
        if not str(payload.get("next_page") or "").strip():
            break
        page += 1
        if page > 40:
            logger.warning("키워드 %r: page 상한(40) 도달, 중단", keyword)
            break

    return saved_ok, new_ids


def run_collect_broll(
    keywords: Iterable[str],
    *,
    per_keyword: Optional[int] = None,
    min_quality: Optional[int] = None,
    max_file_bytes: Optional[int] = None,
) -> Dict[str, Any]:
    _load_dotenv()
    per_kw = per_keyword if per_keyword is not None else _env_int("BROLL_COLLECT_PER_KEYWORD", DEFAULT_PER_KEYWORD)
    min_q = min_quality if min_quality is not None else _env_int("BROLL_COLLECT_MIN_QUALITY", DEFAULT_MIN_QUALITY)
    min_q = max(0, min(100, min_q))
    max_bytes = max_file_bytes if max_file_bytes is not None else _max_download_bytes()

    stock_dir, raw_dir, rejected_dir, previews_dir, index_path = _stock_paths()
    _ensure_dirs(stock_dir, raw_dir, rejected_dir, previews_dir, index_path.parent)
    cleaned = _cleanup_raw_part_files(raw_dir)
    if cleaned:
        logger.info("startup cleanup: .part 파일 %s개 제거", cleaned)

    kws = [clean_text(k) for k in keywords if clean_text(k)]
    if not kws:
        env_kw = os.getenv("BROLL_COLLECT_KEYWORDS", "")
        kws = [clean_text(x) for x in env_kw.split(",") if clean_text(x)]
    if not kws:
        raise RuntimeError("키워드가 없습니다. 인자로 넘기거나 BROLL_COLLECT_KEYWORDS 를 설정하세요.")

    env = _load_index_envelope(index_path)
    existing_ids = _existing_pexels_ids(list(env.get("items") or []))

    session = _build_requests_session()
    session.headers.update(_pexels_headers())

    summary: Dict[str, Any] = {
        "keywords": kws,
        "per_keyword": per_kw,
        "min_quality": min_q,
        "max_file_bytes": max_bytes,
        "part_cleaned_on_start": cleaned,
        "results": {},
    }
    total_saved = 0
    try:
        for kw in kws:
            n, existing_ids = collect_keyword(
                keyword=kw,
                session=session,
                raw_dir=raw_dir,
                rejected_dir=rejected_dir,
                previews_dir=previews_dir,
                index_path=index_path,
                stock_dir=stock_dir,
                max_new=per_kw,
                min_quality=min_q,
                existing_ids=existing_ids,
                max_file_bytes=max_bytes,
            )
            summary["results"][kw] = n
            total_saved += n
    except KeyboardInterrupt:
        summary["interrupted"] = True
        summary["total_saved"] = total_saved
        summary["index_path"] = str(index_path)
        logger.warning("collect-broll 사용자 중단(Ctrl+C). 지금까지 저장 %s건", total_saved)
        raise
    summary["total_saved"] = total_saved
    summary["index_path"] = str(index_path)
    return summary


def load_broll_index_items(index_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """렌더링·도구용: 인덱스의 items 목록 (파일 없으면 빈 리스트)."""
    _, _, _, _, default_index = _stock_paths()
    path = index_path or default_index
    env = _load_index_envelope(path)
    items = env.get("items")
    if not isinstance(items, list):
        return []
    return [
        x for x in items
        if isinstance(x, dict)
        and not is_macos_metadata_file(Path(str(x.get("local_path") or x.get("path") or "")))
    ]


def filter_broll_by_keyword(items: Iterable[Dict[str, Any]], keyword: str) -> List[Dict[str, Any]]:
    q = clean_text(keyword).lower()
    if not q:
        return list(items)
    out: List[Dict[str, Any]] = []
    for it in items:
        kw = str(it.get("keyword") or "").lower()
        title = str(it.get("title") or "").lower()
        query = str(it.get("query") or "").lower()
        if q in kw or q in title or q in query:
            out.append(it)
    return out


def filter_broll_by_tag(items: Iterable[Dict[str, Any]], tag: str) -> List[Dict[str, Any]]:
    q = clean_text(tag).lower()
    if not q:
        return list(items)
    out: List[Dict[str, Any]] = []
    for it in items:
        tags = it.get("tags") if isinstance(it.get("tags"), list) else []
        flat = " ".join(str(t).lower() for t in tags)
        if q in flat:
            out.append(it)
    return out


def pick_random_broll(
    items: Sequence[Dict[str, Any]],
    *,
    rng: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """숏츠용 랜덤 1건 (비어 있으면 None)."""
    seq = list(items)
    if not seq:
        return None
    import random

    r = rng or random.Random()
    return r.choice(seq)


def run_collect_main(argv: Optional[List[str]] = None) -> int:
    """스크립트 직접 실행용 진입점."""
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    _load_dotenv()
    parser = argparse.ArgumentParser(description="Pexels 세로형 B-roll 수집")
    parser.add_argument(
        "--keyword",
        action="append",
        dest="keywords",
        default=None,
        help="검색 키워드 (여러 번 지정 가능). 미지정 시 BROLL_COLLECT_KEYWORDS",
    )
    parser.add_argument("--limit", type=int, default=None, help="키워드당 최대 신규 건수")
    parser.add_argument("--min-quality", type=int, default=None, help="이 점수 미만은 rejected")
    args = parser.parse_args(argv)

    kws = args.keywords
    if not kws:
        kws = []
    try:
        out = run_collect_broll(
            kws,
            per_keyword=args.limit,
            min_quality=args.min_quality,
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    except KeyboardInterrupt:
        logger.warning("종료: KeyboardInterrupt")
        return 130
    except Exception as exc:
        logger.exception("collect_broll 실패: %s", exc)
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(run_collect_main())
