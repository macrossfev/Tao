#!/usr/bin/env python3
"""tao-media · 影音中心 Agent 入口（工单 tao-media-1224）.

席位/脚本用它与网页界面共用同一份下载任务和本地媒体库（同一个 backend.media 存储）。
数据目录＝$TAO_MEDIA_DATA_DIR，缺省回退 $APP_DIR/data（与后端服务一致），再回退 ./data。

用法（输出一律 UTF-8 JSON）：
  python3 backend/media_cli.py overview                     # 库＋任务＋aria2 状态一屏
  python3 backend/media_cli.py add-uri 'magnet:?xt=urn:btih:…'
  python3 backend/media_cli.py add-file /share/download/xx/sample.mp4
  python3 backend/media_cli.py refresh                      # 轮询 aria2、收完成入库
  python3 backend/media_cli.py pause|resume|remove <任务id>
  python3 backend/media_cli.py remove-entry <媒体id>         # 只注销不删文件
  python3 backend/media_cli.py set-aria2 <rpc地址>          # 只收地址；secret 走网页「影音→设置」，不进命令行
  python3 backend/media_cli.py sop                           # 打印通用下载 SOP 路径（backend/media_SOP.md）

红线：本入口不转码、不截图；未完成任务不入库；删除库条目不动磁盘文件。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import media  # noqa: E402


def data_dir() -> Path:
    for var in ("TAO_MEDIA_DATA_DIR", "APP_DIR"):
        v = os.environ.get(var)
        if v:
            return Path(v) / "data"
    return Path(__file__).resolve().parent.parent / "data"


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=1))


def main(argv: list[str]) -> int:
    d = data_dir()
    cmd = argv[0] if argv else "overview"
    try:
        if cmd == "overview":
            _print(media.overview(d))
        elif cmd == "add-uri" and len(argv) >= 2:
            task = media.add_uri(d, argv[1])
            _print({"task": task, **media.refresh(d)})
        elif cmd == "add-file" and len(argv) >= 2:
            entry = media.add_file_entry(d, argv[1])
            _print({"entry": entry, "library": media.list_library(d)})
        elif cmd == "refresh":
            _print(media.refresh(d))
        elif cmd in ("pause", "resume", "remove") and len(argv) >= 2:
            fn = {"pause": media.pause_task, "resume": media.resume_task, "remove": media.remove_task}[cmd]
            _print(fn(d, argv[1]))
        elif cmd == "remove-entry" and len(argv) >= 2:
            _print({"removed": media.remove_entry(d, argv[1]), "library": media.list_library(d)})
        elif cmd == "set-aria2" and len(argv) >= 2:
            if len(argv) >= 3:
                # review-r1 第2轮：secret 不收命令行参数（进程列表/历史/聊天可见）
                print(json.dumps({"error": "secret 不收命令行参数——请到网页「影音→设置」保存，或让用户在界面填"}, ensure_ascii=False), file=sys.stderr)
                return 2
            cfg = media.load_config(d)
            cfg["aria2"]["url"] = argv[1]
            media.save_config(d, cfg)
            _print({"aria2": media.masked_aria2(cfg), "state": media.aria2_state(cfg)})
        elif cmd == "sop":
            print(Path(__file__).resolve().parent / "media_SOP.md")
        else:
            print("不认识的命令或参数不够，跑 help 看用法", file=sys.stderr)
            return 2
        return 0
    except media.MediaError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except media.Aria2Error as e:
        print(json.dumps({"error": str(e), "kind": e.kind}, ensure_ascii=False), file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
