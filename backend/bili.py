"""tao-bili-1224 B站音频选装模块（个人选装，默认关闭；仅 5917 测试部署启用）。

只认公开 BV 号／标准视频链接；yt-dlp 取 M4A、ffmpeg 按投稿章节流复制（不转码）；
按章节入库，无章节整轨；完成才登记（复用 media.add_file_entries 的批量原子路径）。
第2轮（veda 验收）：输出一律落 inbox 白名单根下按任务隔离的目录（防同名互盖）；
仅收实际 m4a（取到其他容器一律拒，不转码）；同名章自动加序号；
新增 /api/media/bili/probe 仅模拟探元数据（不取媒体、无实站 POST）；
真实取流另受 download_enabled 开关（本轮 false＝仅元数据模式）。
回退＝停用（bili.json enabled:false）＋删除本文件与挂载行；不改 media.py。
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import media as _m

_BV_RX = re.compile(r"^BV[0-9A-Za-z]{10}$")
_URL_RX = re.compile(r"^https?://www\.bilibili\.com/video/(BV[0-9A-Za-z]{10})(?:[/?#].*)?$")
_TITLE_RX = re.compile(r'[\\/:*?"<>|]')


def bili_config_path(data_dir: Path) -> Path:
    return _m.media_dir(data_dir) / "bili.json"


def default_bili_config(data_dir: Path) -> dict:
    return {"kind": "tao-bili-config", "schema": 2, "enabled": False, "download_enabled": False,
            "ytdlp": "", "ffmpeg": "", "outbox": ""}


def load_bili_config(data_dir: Path) -> dict:
    cfg = default_bili_config(data_dir)
    raw = _m._read_json(bili_config_path(data_dir), None)
    if isinstance(raw, dict):
        for k in ("enabled", "download_enabled", "ytdlp", "ffmpeg", "outbox"):
            if k in raw:
                cfg[k] = raw[k]
    return cfg


def save_bili_config(data_dir: Path, cfg: dict) -> dict:
    keep = {k: cfg.get(k) for k in ("kind", "schema", "enabled", "download_enabled", "ytdlp", "ffmpeg", "outbox")}
    _m._atomic_write(bili_config_path(data_dir), keep)
    return keep


def normalize_url(raw: str) -> str:
    """只认公开 BV 号或 www.bilibili.com 标准视频链接；其余一律拒。"""
    s = str(raw or "").strip()
    if _BV_RX.match(s):
        return "https://www.bilibili.com/video/" + s
    m = _URL_RX.match(s)
    if m:
        return "https://www.bilibili.com/video/" + m.group(1)
    raise _m.MediaError("只认公开 BV 号或 www.bilibili.com/video/BV… 标准链接（b23.tv 等短链与站外链接不收）")


def tasks_path(data_dir: Path) -> Path:
    return _m.media_dir(data_dir) / "bili-tasks.json"


def load_tasks(data_dir: Path) -> list[dict]:
    data = _m._read_json(tasks_path(data_dir), [])
    return [e for e in data if isinstance(e, dict)]


def save_tasks(data_dir: Path, tasks: list[dict]) -> None:
    _m._atomic_write(tasks_path(data_dir), tasks)


def outbox_root(data_dir: Path, cfg: dict) -> Path:
    """输出根：必须在媒体白名单内（默认 inbox）。"""
    return Path(cfg.get("outbox") or _m.default_inbox(data_dir))


def _safe_name(title: str) -> str:
    return _TITLE_RX.sub(" ", str(title or "")).strip() or "track"


def _uniq_dst(dst: Path) -> Path:
    """同名章防互盖：存在即加 -2、-3…。"""
    if not dst.exists():
        return dst
    i = 2
    while True:
        cand = dst.with_name(f"{dst.stem}-{i}{dst.suffix}")
        if not cand.exists():
            return cand
        i += 1


def _run(cmd: list[str], timeout: int) -> str:
    """固定参数列表子进程；不经过 shell，命令行不拼用户字符串。"""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise _m.MediaError(f"工具超时（{timeout}s）")
    except OSError as e:
        raise _m.MediaError(f"工具不可执行：{e}")
    if p.returncode != 0:
        tail = (p.stderr or p.stdout or "").strip().splitlines()
        raise _m.MediaError("工具失败：" + (tail[-1][:200] if tail else f"exit {p.returncode}"))
    return p.stdout


def _probe_chapters(cfg: dict, page_url: str) -> tuple[dict, list[dict]]:
    """仅元数据模拟：--simulate 下 yt-dlp 不取媒体流。"""
    out = _run([cfg["ytdlp"], "--no-playlist", "--no-warnings", "--simulate",
                "--dump-single-json", page_url], 120)
    try:
        info = json.loads(out or "{}")
    except json.JSONDecodeError:
        raise _m.MediaError("yt-dlp 回包不是 JSON")
    chapters = info.get("chapters") or []
    title = _safe_name(info.get("title") or "bili-audio")
    return {"title": title, "uploader": str(info.get("uploader") or "")}, chapters


def _fetch_audio(cfg: dict, page_url: str, work: Path) -> Path:
    """取流到任务隔离目录；仅收实际 m4a（其他容器一律拒，不转码）。"""
    work.mkdir(parents=True, exist_ok=True)
    _run([cfg["ytdlp"], "--no-playlist", "--no-warnings", "-f",
          "bestaudio[ext=m4a]/bestaudio", "-o", str(work / "full.%(ext)s"), page_url], 1800)
    got = [p for p in work.glob("full.*") if p.is_file()]
    if len(got) != 1:
        raise _m.MediaError("取流产物不明确（应为恰好一个 full.<ext>）")
    if got[0].suffix.lower() != ".m4a":
        raise _m.MediaError(f"取到的是 {got[0].suffix} 不是 m4a：按配方不转码，拒绝入库")
    if got[0].stat().st_size == 0:
        raise _m.MediaError("音频流为空")
    return got[0]


def _split(cfg: dict, full: Path, chapters: list[dict]) -> list[Path]:
    made: list[Path] = []
    for i, ch in enumerate(chapters, 1):
        name = f"{i:02d}-{_safe_name(ch.get('title') or f'chapter{i}')}.m4a"
        dst = _uniq_dst(full.parent / name)
        _run([cfg["ffmpeg"], "-y", "-i", str(full), "-ss", f"{ch.get('start_time', 0):.3f}",
              "-to", f"{ch.get('end_time', 0):.3f}", "-c", "copy", str(dst)], 600)
        if not dst.is_file() or dst.stat().st_size == 0:
            raise _m.MediaError(f"章节切分失败：{name}")
        made.append(dst)
    return made


def process_task(data_dir: Path, task_id: str) -> None:
    """工作线程：探元数据→取流→切分→完成才批量入库。失败落任务状态，不碰库。"""
    cfg = load_bili_config(data_dir)

    def fail(msg: str) -> None:
        ts = load_tasks(data_dir)
        for t in ts:
            if t.get("id") == task_id:
                t["state"], t["error"], t["finished_at"] = "error", msg, time.strftime("%F %T")
        save_tasks(data_dir, ts)

    try:
        if not cfg.get("enabled"):
            raise _m.MediaError("B站入口未启用（bili.json enabled=false）")
        if not cfg.get("download_enabled"):
            raise _m.MediaError("真实下载未启用（本轮仅元数据探查；download_enabled=false）")
        for k in ("ytdlp", "ffmpeg"):
            if not cfg.get(k):
                raise _m.MediaError(f"工具未配置：{k}")
        page_url = normalize_url(_task_url(data_dir, task_id))
        ts = load_tasks(data_dir)
        for t in ts:
            if t.get("id") == task_id:
                t["state"] = "downloading"
        save_tasks(data_dir, ts)

        info, chapters = _probe_chapters(cfg, page_url)
        root = outbox_root(data_dir, cfg)
        work = root / f"{info['title']}.{task_id}"   # 按任务隔离，防同名互盖
        full = _fetch_audio(cfg, page_url, work)
        ts = load_tasks(data_dir)
        for t in ts:
            if t.get("id") == task_id:
                t["state"] = "splitting"
        save_tasks(data_dir, ts)

        made = _split(cfg, full, chapters) if chapters else [full]
        _m.add_file_entries(data_dir, [str(p) for p in made], source="bili")
        ts = load_tasks(data_dir)
        for t in ts:
            if t.get("id") == task_id:
                t["state"] = "done"
                t["chapters"] = len(chapters)
                t["tracks"] = len(made)
                t["title"] = info["title"]
                t["finished_at"] = time.strftime("%F %T")
        save_tasks(data_dir, ts)
    except _m.MediaError as e:
        fail(str(e))
    except Exception as e:  # 线程内兜底：不把异常抛给事件循环
        fail(f"内部错误：{type(e).__name__}")


def _task_url(data_dir: Path, task_id: str) -> str:
    for t in load_tasks(data_dir):
        if t.get("id") == task_id:
            return str(t.get("url") or "")
    raise _m.MediaError("任务不存在")


class BiliBody(BaseModel):
    url: str


def router(data_dir: Path) -> APIRouter:
    r = APIRouter()

    def _bad(e: _m.MediaError) -> HTTPException:
        return HTTPException(status_code=400, detail=str(e))

    @r.get("/api/media/bili/config")
    def api_bili_config():
        cfg = load_bili_config(data_dir)
        return {"enabled": bool(cfg.get("enabled")),
                "download_enabled": bool(cfg.get("download_enabled")),
                "ytdlp": bool(cfg.get("ytdlp")), "ffmpeg": bool(cfg.get("ffmpeg"))}

    @r.get("/api/media/bili/tasks")
    def api_bili_tasks():
        return {"tasks": load_tasks(data_dir)}

    @r.post("/api/media/bili/probe")
    def api_bili_probe(body: BiliBody):
        """仅元数据模拟：不取媒体流、无实站 POST、不落任何任务与库。"""
        cfg = load_bili_config(data_dir)
        if not cfg.get("enabled"):
            raise HTTPException(status_code=403, detail="B站入口未启用（个人选装，bili.json enabled=false）")
        if not cfg.get("ytdlp"):
            raise HTTPException(status_code=503, detail="yt-dlp 未配置")
        try:
            url = normalize_url(body.url)
            info, chapters = _probe_chapters(cfg, url)
        except _m.MediaError as e:
            raise _bad(e)
        return {"title": info["title"], "uploader": info["uploader"],
                "chapters": [{"title": c.get("title"), "start": c.get("start_time"),
                              "end": c.get("end_time")} for c in chapters]}

    @r.post("/api/media/bili")
    def api_bili_add(body: BiliBody):
        cfg = load_bili_config(data_dir)
        if not cfg.get("enabled"):
            raise HTTPException(status_code=403, detail="B站入口未启用（个人选装，bili.json enabled=false）")
        if not cfg.get("download_enabled"):
            raise HTTPException(status_code=403, detail="真实下载未启用（本轮仅元数据探查；download_enabled=false）")
        try:
            url = normalize_url(body.url)
        except _m.MediaError as e:
            raise _bad(e)
        tasks = load_tasks(data_dir)
        task = {"id": uuid.uuid4().hex[:12], "url": url, "state": "queued",
                "created_at": time.strftime("%F %T")}
        tasks.insert(0, task)
        save_tasks(data_dir, tasks)
        threading.Thread(target=process_task, args=(data_dir, task["id"]), daemon=True).start()
        return {"tasks": load_tasks(data_dir), "task": task}

    return r
