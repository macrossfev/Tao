#!/usr/bin/env python3
"""tao-media-1224 影音中心测试（第1班）.

范围：路径守卫、媒体类型、库增删、Range 解析与流式端点、下载状态机
（桩 aria2 JSON-RPC，不起真下载器、不碰共享下载器、不用真实资源）、
无连接态、secret 不回显。合成样例全部落 pytest tmp_path。
"""
from __future__ import annotations

import asyncio
import json
import socket
import struct
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import media  # noqa: E402


# ---------------------------------------------------------------- fixtures

def make_wav(path: Path, seconds: float = 0.2, freq: int = 440) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        frames = bytearray()
        n = int(8000 * seconds)
        for i in range(n):
            v = int(12000 * (1 if (i // 400) % 2 else -1))  # 方波，免 sin
            frames += struct.pack("<h", v)
        w.writeframes(bytes(frames))


class _StubAria2(BaseHTTPRequestHandler):
    """最小 aria2 JSON-RPC 桩：addUri/tellStatus/pause/unpause/forceRemove/getVersion。"""

    server_version = "StubAria2/1"

    def log_message(self, *a):  # noqa: N802 — 静音
        pass

    def do_POST(self):  # noqa: N802
        ln = int(self.headers.get("content-length") or 0)
        req = json.loads(self.rfile.read(ln).decode("utf-8"))
        method = req.get("method")
        params = req.get("params") or []
        # 真 aria2 的 params[0] 是 token:secret——桩同样剥掉，保持语义一致
        if params and isinstance(params[0], str) and params[0].startswith("token:"):
            params = params[1:]
        st = self.server.state
        st["calls"].append(method)
        st["params"].append((method, list(params)))
        try:
            if method == "aria2.getVersion":
                result = {"version": "stub-1"}
            elif method == "aria2.addUri":
                gid = f"g{len(st['gids']) + 1}"
                st["gids"].append(gid)
                st["status"][gid] = json.loads(json.dumps(st["next_status"]))
                result = gid
            elif method == "aria2.tellStatus":
                gid = params[0]
                result = st["status"][gid]
            elif method == "aria2.pause":
                result = params[0]
            elif method == "aria2.unpause":
                result = params[0]
            elif method == "aria2.forceRemove":
                result = params[0]
            else:
                result = {}
            body = json.dumps({"jsonrpc": "2.0", "id": req.get("id"), "result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:  # noqa: BLE001
            body = json.dumps({"jsonrpc": "2.0", "id": req.get("id"),
                               "error": {"message": str(e)}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


@pytest.fixture()
def env(tmp_path: Path):
    data = tmp_path / "data"
    inbox = data / "media" / "inbox"
    inbox.mkdir(parents=True)
    cfg = media.default_config(data)
    cfg["roots"] = [str(inbox)]
    media.save_config(data, cfg)
    return {"data": data, "inbox": inbox, "root": tmp_path}


@pytest.fixture()
def client(env):
    # 本机 httpx 0.28 与旧 starlette TestClient 不兼容：走 AsyncClient＋ASGITransport，
    # 测试里用 _rx() 同步驱动（ASGITransport 不持连接，跨事件循环可复用）。
    app = FastAPI()
    app.include_router(media.router(env["data"], Path(__file__).resolve().parent.parent / "frontend"))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


def _rx(coro):
    return asyncio.run(coro)


@pytest.fixture()
def dead_port():
    """当前空闲的回环端口（绑了再放，大概率仍空闲）——模拟 aria2 端口没人听。"""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture()
def stub_aria2():
    srv = HTTPServer(("127.0.0.1", 0), _StubAria2)
    srv.state = {"calls": [], "params": [], "gids": [], "status": {}, "next_status": {}}
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{srv.server_port}/jsonrpc", srv
    srv.shutdown()


# ---------------------------------------------------------------- 纯逻辑

def test_media_kind():
    assert media.media_kind("a.mp3") == "audio"
    assert media.media_kind("b.FLAC") == "audio"
    assert media.media_kind("c.mkv") == "video"
    assert media.media_kind("d.txt") is None
    assert media.media_kind("noext") is None


def test_parse_range():
    assert media.parse_range(None, 100) is None
    assert media.parse_range("bytes=0-4", 100) == (0, 4)
    assert media.parse_range("bytes=10-", 100) == (10, 99)
    assert media.parse_range("bytes=-5", 100) == (95, 99)
    assert media.parse_range("bytes=-5", 3) == (0, 2)
    assert media.parse_range("bytes=95-200", 100) == (95, 99)
    assert media.parse_range("bytes=100-", 100) == "invalid"
    assert media.parse_range("bytes=-0", 100) == "invalid"
    assert media.parse_range("bytes=0-0", 100) == (0, 0)
    assert media.parse_range("bytes=0-4,10-20", 100) is None   # 多段按整文件
    assert media.parse_range("bytes=0-9", 0) == "invalid"


def test_path_guard(env):
    inbox = env["inbox"]
    wav = inbox / "ok.wav"
    make_wav(wav)
    e = media.add_file_entry(env["data"], str(wav))
    assert e["kind"] == "audio" and e["title"] == "ok"
    # 白名单外
    outside = env["root"] / "outside.wav"
    make_wav(outside)
    with pytest.raises(media.MediaError):
        media.add_file_entry(env["data"], str(outside))
    # 相对路径
    with pytest.raises(media.MediaError):
        media.add_file_entry(env["data"], "media/inbox/ok.wav")
    # 不存在
    with pytest.raises(media.MediaError):
        media.add_file_entry(env["data"], str(inbox / "ghost.mp3"))
    # 非媒体扩展名
    txt = inbox / "note.txt"
    txt.write_text("x", encoding="utf-8")
    with pytest.raises(media.MediaError):
        media.add_file_entry(env["data"], str(txt))
    # 穿越写法（不存在的文件，靠白名单判断先拦）
    with pytest.raises(media.MediaError):
        media.add_file_entry(env["data"], str(inbox / ".." / "escape.mp3"))


def test_library_add_list_remove(env):
    inbox = env["inbox"]
    make_wav(inbox / "a.wav")
    (inbox / "b.mp4").write_bytes(b"\x00\x00\x00\x18ftypiso6")  # 伪 mp4 头，够注册判断
    e1 = media.add_file_entry(env["data"], str(inbox / "a.wav"))
    e2 = media.add_file_entry(env["data"], str(inbox / "b.mp4"))
    lib = media.list_library(env["data"])
    assert [x["id"] for x in lib["audio"]] == [e1["id"]]
    assert [x["id"] for x in lib["video"]] == [e2["id"]]
    # 幂等
    again = media.add_file_entry(env["data"], str(inbox / "a.wav"))
    assert again.get("existing") is True
    assert len(media.list_library(env["data"])["audio"]) == 1
    # 删除只注销：文件还在
    assert media.remove_entry(env["data"], e1["id"]) is True
    assert media.remove_entry(env["data"], e1["id"]) is False
    assert (inbox / "a.wav").is_file()
    assert media.list_library(env["data"])["audio"] == []


# ---------------------------------------------------------------- 下载链路（桩 aria2）

def _configure_aria2(env, url):
    cfg = media.load_config(env["data"])
    cfg["aria2"] = {"url": url, "secret": "s3cret"}
    media.save_config(env["data"], cfg)


def test_download_flow_completes_into_library(env, stub_aria2):
    url, srv = stub_aria2
    _configure_aria2(env, url)
    done_file = env["inbox"] / "done-sample.wav"
    make_wav(done_file)
    srv.state["next_status"] = {
        "status": "complete", "totalLength": "2048", "completedLength": "2048",
        "downloadSpeed": "0", "errorMessage": "",
        "bittorrent": {"info": {"name": "磁力任务名"}},
        "files": [{"path": str(done_file)}],
    }
    task = media.add_uri(env["data"], "magnet:?xt=urn:btih:0123456789abcdef")
    view = media.refresh(env["data"])
    t = view["tasks"][0]
    assert t["id"] == task["id"] and t["status"] == "done"
    assert t["name"] == "磁力任务名" and t["media_ids"]
    lib = media.list_library(env["data"])
    assert lib["audio"] and lib["audio"][0]["source"] == "download"
    # 未完成不入库：active 任务没有 media_ids
    srv.state["next_status"] = {
        "status": "active", "totalLength": "100", "completedLength": "10",
        "downloadSpeed": "5", "errorMessage": "", "bittorrent": {},
        "files": [{"path": str(env['inbox'] / 'partial.bin')}],
    }
    media.add_uri(env["data"], "http://127.0.0.1:1/file.mp3")
    view = media.refresh(env["data"])
    act = [t for t in view["tasks"] if t["status"] == "active"][0]
    assert act["completed"] == 10 and act["media_ids"] == []
    assert len(media.list_library(env["data"])["audio"]) == 1
    # 暂停/恢复/删除
    tid = act["id"]
    assert media.pause_task(env["data"], tid)["status"] == "paused"
    assert media.resume_task(env["data"], tid)["status"] == "active"
    assert media.remove_task(env["data"], tid) == {"removed": True}
    assert all(t["id"] != tid for t in media.load_downloads(env["data"]))
    assert "aria2.pause" in srv.state["calls"] and "aria2.forceRemove" in srv.state["calls"]


def test_aria2_unreachable_state(env, dead_port):
    # 未配置
    assert media.aria2_state(media.load_config(env["data"])) == "not_configured"
    # 配了但端口没人听
    _configure_aria2(env, f"http://127.0.0.1:{dead_port}/jsonrpc")
    assert media.aria2_state(media.load_config(env["data"])) == "unreachable"
    with pytest.raises(media.Aria2Error) as ei:
        media.add_uri(env["data"], "http://127.0.0.1:1/x.mp3")
    assert ei.value.kind == "unreachable"
    view = media.downloads_view(env["data"])
    assert view["aria2"]["state"] == "unreachable"
    assert view["aria2"]["has_secret"] is True
    assert "s3cret" not in json.dumps(view)  # secret 不回显


def test_uri_whitelist(env, stub_aria2):
    url, _srv = stub_aria2
    _configure_aria2(env, url)
    with pytest.raises(media.MediaError):
        media.add_uri(env["data"], "ftp://x/y")
    with pytest.raises(media.MediaError):
        media.add_uri(env["data"], "magnet:?dn=no-hash")
    with pytest.raises(media.MediaError):
        media.add_uri(env["data"], "file:///etc/passwd")


# ---------------------------------------------------------------- HTTP 层

def test_http_stream_range(env, client):
    inbox = env["inbox"]
    make_wav(inbox / "song.wav")
    e = media.add_file_entry(env["data"], str(inbox / "song.wav"))
    full = (inbox / "song.wav").read_bytes()
    # 整文件
    r = _rx(client.get(f"/api/media/file/{e['id']}"))
    assert r.status_code == 200
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["content-type"] == "audio/wav"
    assert r.content == full
    # 区间
    r = _rx(client.get(f"/api/media/file/{e['id']}", headers={"Range": "bytes=2-5"}))
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes 2-5/{len(full)}"
    assert r.content == full[2:6]
    # 后缀
    r = _rx(client.get(f"/api/media/file/{e['id']}", headers={"Range": "bytes=-4"}))
    assert r.status_code == 206 and r.content == full[-4:]
    # 越界 → 416
    r = _rx(client.get(f"/api/media/file/{e['id']}", headers={"Range": f"bytes={len(full)}-"}))
    assert r.status_code == 416
    assert r.headers["content-range"] == f"bytes */{len(full)}"
    # 未知 id → 400
    assert _rx(client.get("/api/media/file/deadbeef")).status_code == 400


def test_http_downloads_and_config(env, client, stub_aria2):
    url, _srv = stub_aria2
    # 未配置时加任务 → 503
    r = _rx(client.post("/api/media/downloads", json={"uri": "magnet:?xt=urn:btih:0123456789abcdef"}))
    assert r.status_code == 503
    # 配置写入（secret 留空＝保持不变），回包与文件都不含明文
    cfgput = _rx(client.put("/api/media/config", json={
        "aria2_url": url, "aria2_secret": "topsecret", "inbox": str(env["inbox"]), "roots": []}))
    assert cfgput.status_code == 200
    assert "topsecret" not in json.dumps(cfgput.json())
    raw = (env["data"] / "media" / "config.json").read_text()
    assert "topsecret" in raw and "has_secret" not in raw
    import os
    assert os.stat(env["data"] / "media" / "config.json").st_mode & 0o777 == 0o600
    # 二次写配置不带 secret → 保留
    _rx(client.put("/api/media/config", json={"aria2_url": url, "aria2_secret": "", "inbox": "", "roots": []}))
    assert media.load_config(env["data"])["aria2"]["secret"] == "topsecret"
    # 加 http 任务（桩 next_status 未设，tellStatus 回空 → 任务停 active；收发链路通）
    inbox = env["inbox"]
    make_wav(inbox / "via-http.wav")
    r = _rx(client.post("/api/media/downloads", json={"uri": "http://127.0.0.1:1/via-http.wav"}))
    assert r.status_code == 200
    tasks = r.json()["tasks"]
    assert tasks and tasks[0]["uri"].endswith("via-http.wav")
    assert tasks[0]["status"] == "active"
    # 坏 URI → 400
    assert _rx(client.post("/api/media/downloads", json={"uri": "gopher://x"})).status_code == 400
    # 静态码可达
    assert _rx(client.get("/media.js")).status_code == 200
    assert _rx(client.get("/media.css")).status_code == 200


# ---------------------------------------------------------------- 第2轮新增路径（review-r1）

def test_followedby_metadata_handoff(env, stub_aria2):
    """磁力两段式：元数据 gid 完成（files 空＋followedBy）→ 跟进新 gid；
    任务 id 不变、控制操作指向新 gid、真完成且校验过才 done。"""
    import subprocess
    url, srv = stub_aria2
    _configure_aria2(env, url)
    done_file = env["inbox"] / "followed.wav"
    make_wav(done_file)
    task = media.add_uri(env["data"], "magnet:?xt=urn:btih:aaaa bbbb".replace(" ", ""))
    gid_meta = task["gid"]
    # 元数据完成态：无文件清单＋followedBy
    srv.state["status"][gid_meta] = {
        "status": "complete", "totalLength": "0", "completedLength": "0",
        "downloadSpeed": "0", "errorMessage": "",
        "bittorrent": {"info": {"name": "交接后的真名"}},
        "files": [], "followedBy": ["g-follow"],
    }
    # 实际下载 gid：complete＋带 length 的真文件
    srv.state["status"]["g-follow"] = {
        "status": "complete", "totalLength": str(done_file.stat().st_size),
        "completedLength": str(done_file.stat().st_size),
        "downloadSpeed": "0", "errorMessage": "",
        "bittorrent": {"info": {"name": "交接后的真名"}},
        "files": [{"path": str(done_file), "length": str(done_file.stat().st_size), "selected": "true"}],
    }
    view = media.refresh(env["data"])
    t = [x for x in view["tasks"] if x["id"] == task["id"]][0]
    assert t["gid"] == "g-follow"                 # 跟进到实际下载
    assert t.get("meta_phase") == "followed"
    assert t["name"] == "交接后的真名"
    assert t["status"] == "done" and t["media_ids"], t
    lib = media.list_library(env["data"])
    assert lib["audio"] and lib["audio"][0]["title"] == "followed"
    # 控制操作指向新 gid（pause 发的就是 g-follow）
    media.pause_task(env["data"], task["id"])
    pause_calls = [p for m, p in srv.state["params"] if m == "aria2.pause"]
    assert pause_calls and pause_calls[-1][0] == "g-follow", pause_calls
    # 旧假完成自愈：done 且无 media_ids 的任务在 refresh 里重查并被新逻辑纠正
    t2 = dict(task)
    t2.update({"id": "thealing", "gid": "g-follow", "status": "done", "media_ids": []})
    tasks = media.load_downloads(env["data"])
    tasks.append(t2)
    media.save_downloads(env["data"], tasks)
    view = media.refresh(env["data"])
    healed = [x for x in view["tasks"] if x["id"] == "thealing"][0]
    assert healed["status"] == "done" and healed["media_ids"], healed


def test_fake_completion_rejected(env, stub_aria2):
    """假完成拒绝：无文件清单／缺失／0字节／大小不符，一律不能冒完成。"""
    url, srv = stub_aria2
    _configure_aria2(env, url)
    real = env["inbox"] / "real.wav"
    make_wav(real)
    zero = env["inbox"] / "zero.mp3"
    zero.write_bytes(b"")
    short = env["inbox"] / "short.flac"
    short.write_bytes(b"\x00" * 50)
    gone = env["inbox"] / "ghost.ogg"
    cases = [
        ("magnet:?xt=urn:btih:" + "11" * 20, {"files": []},
         "没带文件清单"),
        ("magnet:?xt=urn:btih:" + "22" * 20,
         {"files": [{"path": str(gone), "length": "100", "selected": "true"}]}, "缺失"),
        ("magnet:?xt=urn:btih:" + "33" * 20,
         {"files": [{"path": str(zero), "length": "100", "selected": "true"}]}, "0 字节"),
        ("magnet:?xt=urn:btih:" + "44" * 20,
         {"files": [{"path": str(short), "length": "1000", "selected": "true"}]}, "大小不符"),
    ]
    before = len(media.list_library(env["data"])["audio"]) + len(media.list_library(env["data"])["video"])
    for i, (uri, extra, why) in enumerate(cases):
        task = media.add_uri(env["data"], uri)
        gid = task["gid"]
        srv.state["status"][gid] = {
            "status": "complete", "totalLength": "1000", "completedLength": "1000",
            "downloadSpeed": "0", "errorMessage": "", "bittorrent": {}, **extra}
        view = media.refresh(env["data"])
        t = [x for x in view["tasks"] if x["id"] == task["id"]][0]
        assert t["status"] == "error", f"case{i}({why}): {t}"
        assert "完成校验未过" in t["error"], t
        assert t["media_ids"] == []
    after = len(media.list_library(env["data"])["audio"]) + len(media.list_library(env["data"])["video"])
    assert after == before, "假完成不得入库"
    # 反例：同一份文件 length 对上时能正常 done（确认严格校验没有误杀）
    ok_uri = "magnet:?xt=urn:btih:" + "55" * 20
    task = media.add_uri(env["data"], ok_uri)
    gid = task["gid"]
    real_size = real.stat().st_size
    srv.state["status"][gid] = {
        "status": "complete", "totalLength": str(real_size), "completedLength": str(real_size),
        "downloadSpeed": "0", "errorMessage": "",
        "files": [{"path": str(real), "length": str(real_size), "selected": "true"}]}
    view = media.refresh(env["data"])
    t = [x for x in view["tasks"] if x["id"] == task["id"]][0]
    assert t["status"] == "done" and t["media_ids"], t


def test_cli_refuses_secret_arg(env):
    """review-r1：secret 不收命令行参数——显式拒绝并指去设置端。"""
    import os
    import subprocess
    import sys
    e = dict(os.environ, TAO_MEDIA_DATA_DIR=str(env["data"]))
    r = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parent.parent / "backend" / "media_cli.py"),
         "set-aria2", "http://127.0.0.1:6800/jsonrpc", "leaked-secret"],
        capture_output=True, text=True, env=e)
    assert r.returncode == 2, r
    assert "不收命令行参数" in r.stderr
    assert media.load_config(env["data"])["aria2"]["secret"] == ""     # secret 没被收下


def test_collection_batch_atomicity(env, stub_aria2):
    """review-r2 第3轮：合集同批原子入库——先有效后坏不得部分入库（核库实际内容，
    不只看任务）；修好后重试 done 且无重复；不以清库回滚。"""
    url, srv = stub_aria2
    _configure_aria2(env, url)
    ok1 = env["inbox"] / "ep01.wav"
    make_wav(ok1)
    bad = env["inbox"] / "ep02.flac"
    bad.write_bytes(b"\x00" * 30)                      # 后件坏：30 字节 ≠ aria2 报的 1000
    ok3 = env["inbox"] / "ep03.ogg"
    make_wav(ok3)
    task = media.add_uri(env["data"], "magnet:?xt=urn:btih:" + "cc" * 20)
    gid = task["gid"]
    lib_before = media.load_library(env["data"])
    srv.state["status"][gid] = {
        "status": "complete", "totalLength": "1000", "completedLength": "1000",
        "downloadSpeed": "0", "errorMessage": "",
        "files": [
            {"path": str(ok1), "length": str(ok1.stat().st_size), "selected": "true"},   # 先有效
            {"path": str(bad), "length": "1000", "selected": "true"},                     # 后坏
            {"path": str(ok3), "length": str(ok3.stat().st_size), "selected": "true"},
            {"path": str(env["inbox"] / "readme.txt"), "selected": "true"},               # 非媒体不算
        ]}
    view = media.refresh(env["data"])
    t = [x for x in view["tasks"] if x["id"] == task["id"]][0]
    assert t["status"] == "error" and "完成校验未过" in t["error"] and "ep02" in t["error"], t
    # 核库实际内容：先有效的 ep01/ep03 也不得进库
    lib_after = media.load_library(env["data"])
    assert lib_after == lib_before, "整批拒绝时库必须一个字节都没动"
    assert not any("ep01" in e["path"] or "ep03" in e["path"] for e in lib_after)
    # 修好坏件（补足到 aria2 报的大小）→ 重试 → done，三条入库且各一次
    bad.write_bytes(b"\x00" * 1000)
    view = media.refresh(env["data"])
    t = [x for x in view["tasks"] if x["id"] == task["id"]][0]
    assert t["status"] == "done" and len(t["media_ids"]) == 3, t
    lib_fixed = media.load_library(env["data"])
    paths = sorted(e["path"] for e in lib_fixed)
    assert paths == sorted(str(x) for x in (ok1, bad, ok3)), paths        # 核库：恰好这三条
    assert len({e["id"] for e in lib_fixed}) == len(lib_fixed)            # 无重复 id
    # 再来一遍同一批（幂等）：不新增条目
    r = media.add_file_entries(env["data"], [str(ok1), str(bad), str(ok3)], source="download")
    assert r["added"] == 0 and len(media.load_library(env["data"])) == len(lib_fixed)
