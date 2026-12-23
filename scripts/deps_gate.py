#!/usr/bin/env python3
"""deps_gate.py — 依赖闸（DEPS 班，2026-12-16；J 定「测和装要统一」）。

把镜像里的依赖清单与仓库里冻结的清单逐行比。开发实例、测试台、出包线三处构建都先过这道闸，
保证「测的那套依赖＝装的那套依赖」。

用法（在哪个目录跑都行，脚本按自身位置找仓库根）：
    python3 scripts/deps_gate.py current
        打印当前底包镜像名（deps/BASE 文件的内容，如 tao-deps:20261216）。
    python3 scripts/deps_gate.py check <镜像>
        依赖闸，两步：
        ① 配方没被改过：deps/<冻结号>/requirements.txt、deps/<冻结号>/Dockerfile.deps
           与仓库里现在的 requirements.txt、Dockerfile.deps 的有效行相同（有效行＝去掉空行与
           注释；注释随便改，指令行一个都不许改）；
        ② 清单逐行相同：起一次性容器（不联网、不挂卷）列出 <镜像> 的 pip 与 dpkg 两份清单，
           与 deps/<冻结号>/pip.txt、dpkg.txt 逐行比。
        退出码：0＝通过；1＝不过（配方变了，或清单有差异；差异行打到屏幕，每份最多 60 行）；
                2＝用法或环境错（文件缺、镜像不存在、docker 命令跑不起来）。
    python3 scripts/deps_gate.py record <镜像> <冻结号>
        冻结用（平时走 scripts/build_deps_image.sh，它建好镜像后调这里）：新建
        deps/<冻结号>/，写入 pip.txt、dpkg.txt、两份配方副本、base.txt。目录已存在就拒绝
        （退出 2）——一个冻结号只对应一套依赖，要换依赖就换新冻结号。
    python3 scripts/deps_gate.py diff <冻结号>
        打印「当前底包（deps/BASE 里的冻结号）」与「<冻结号>」两份冻结清单的差异
        （升依赖的班把这几行抄进回执）。
冻结号＝八位日期（如 20261216），同一天第二次起加 -2、-3。
清单口径（排序后的全文，一行一个包）：
    pip ：pip freeze 2>/dev/null | sort
    dpkg：dpkg-query -W -f='${Package}\\t${Version}\\n' | sort
底包的名字取命名单一真源 product.json 的 image_deps。docker 通道照 scripts/run_product.sh
（DOCKER_HOST 没设且 /run/docker-pilot.sock 在，就用它）。只用标准库。
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
DEPS_DIR = APP_DIR / "deps"
BASE_FILE = DEPS_DIR / "BASE"
RECIPES = ("requirements.txt", "Dockerfile.deps")
LISTS = (
    ("pip", "pip freeze 2>/dev/null | sort"),
    ("dpkg", "dpkg-query -W -f='${Package}\\t${Version}\\n' | sort"),
)
DIRECTIVES = ("# syntax", "# escape")   # Dockerfile 里以 # 开头却算指令的两条
FREEZE_RE = re.compile(r"[0-9]{8}(-[0-9]+)?")
MAX_DIFF_LINES = 60
PILOT_SOCKET = "/run/docker-pilot.sock"


class GateError(Exception):
    """用法或环境错（退出码 2）。"""


def fail(msg: str) -> int:
    print(f"[deps-gate] 错：{msg}", file=sys.stderr)
    return 2


def deps_repo() -> str:
    """底包镜像的仓库名：取 product.json 的 image_deps（命名单一真源）。"""
    return json.loads((APP_DIR / "product.json").read_text(encoding="utf-8"))["image_deps"]


def freeze_id_of(base: str) -> str:
    """从底包镜像名取冻结号（tao-deps:20261216 → 20261216）；形状不对报 GateError。"""
    repo, sep, tag = base.partition(":")
    if not sep or repo != deps_repo() or not FREEZE_RE.fullmatch(tag):
        raise GateError(
            f"deps/BASE 的内容应是 {deps_repo()}:<八位日期>（同一天第二次起加 -2、-3），读到：{base}")
    return tag


def read_base() -> str:
    if not BASE_FILE.is_file():
        raise GateError(
            f"缺 {BASE_FILE}——还没有冻结过底包：先跑 bash scripts/build_deps_image.sh <冻结号>，"
            "再把 deps/BASE 写成底包镜像名（一行）")
    base = BASE_FILE.read_text(encoding="utf-8").strip()
    if not base:
        raise GateError(f"{BASE_FILE} 是空的")
    return base


def recipe_lines(path: Path) -> list:
    """配方里算数的行：去掉空行与注释（# 开头；# syntax、# escape 两条指令行算数），去行尾空白。"""
    out = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        s = ln.rstrip()
        t = s.lstrip()
        if not t or (t.startswith("#") and not t.startswith(DIRECTIVES)):
            continue
        out.append(s)
    return out


def docker_env() -> dict:
    env = dict(os.environ)
    env["PATH"] = "/data/desks/_runtime/bin:" + env.get("PATH", "")
    if not env.get("DOCKER_HOST") and Path(PILOT_SOCKET).exists():
        env["DOCKER_HOST"] = "unix://" + PILOT_SOCKET
    return env


def run_docker(args: list, what: str) -> str:
    try:
        p = subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=600, env=docker_env())
    except FileNotFoundError:
        raise GateError("找不到 docker 命令")
    except subprocess.TimeoutExpired:
        raise GateError(f"{what}：docker 命令超过 600 秒没返回")
    if p.returncode != 0:
        tail = " ｜ ".join((p.stderr or p.stdout).strip().splitlines()[-3:])
        raise GateError(f"{what}：docker 命令失败（退出码 {p.returncode}）：{tail}")
    return p.stdout


def image_list(image: str, name: str) -> str:
    """起一次性容器（不联网、不挂卷）列 <image> 的一份清单，返回全文。"""
    cmd = dict(LISTS)[name]
    return run_docker(["run", "--rm", "--network", "none", "--entrypoint", "sh", image, "-c", cmd],
                      f"列 {image} 的 {name} 清单")


def diff_lines(want: list, got: list) -> list:
    """逐行比的差异：只留「- 冻结清单里有、镜像里没有」「+ 镜像里有、冻结清单里没有」。"""
    return [ln for ln in difflib.unified_diff(want, got, lineterm="", n=0)
            if not ln.startswith(("---", "+++", "@@"))]


def frozen_lines(freeze_id: str, name: str) -> list:
    path = DEPS_DIR / freeze_id / f"{name}.txt"
    if not path.is_file():
        raise GateError(f"缺 {path}")
    return path.read_text(encoding="utf-8").splitlines()


def check(image: str, base: str, lister=None) -> tuple:
    """依赖闸：返回 (退出码, 要打印的行)。lister(镜像, 清单名)→清单全文；不给就起容器去列。"""
    lister = lister or image_list
    fid = freeze_id_of(base)
    out = [f"[deps-gate] 镜像 {image}｜底包 {base}"]
    bad = False
    for name in RECIPES:
        frozen, current = DEPS_DIR / fid / name, APP_DIR / name
        if not frozen.is_file() or not current.is_file():
            raise GateError(f"缺 {frozen if not frozen.is_file() else current}")
        if recipe_lines(frozen) == recipe_lines(current):
            out.append(f"[deps-gate] 配方 {name}：与冻结时相同（{len(recipe_lines(current))} 行有效行）")
        else:
            bad = True
            out.append(f"[deps-gate] 配方 {name}：与冻结时不同——依赖配方改了，底包却还是 {base}；"
                       "要升依赖另立班（bash scripts/build_deps_image.sh <新冻结号>，改 deps/BASE，过全量）")
    for name, _ in LISTS:
        want = frozen_lines(fid, name)
        got = lister(image, name).splitlines()
        d = diff_lines(want, got)
        if d:
            bad = True
            out.append(f"[deps-gate] {name}：冻结 {len(want)} 行，镜像 {len(got)} 行，差异 {len(d)} 行"
                       f"（- 冻结清单里有、镜像里没有；+ 镜像里有、冻结清单里没有；最多列 {MAX_DIFF_LINES} 行）")
            out += ["    " + ln for ln in d[:MAX_DIFF_LINES]]
        else:
            out.append(f"[deps-gate] {name}：冻结 {len(want)} 行，镜像 {len(got)} 行，差异 0 行")
    out.append("[deps-gate] 不过" if bad else "[deps-gate] 通过")
    return (1 if bad else 0), out


def record(image: str, freeze_id: str) -> int:
    if not FREEZE_RE.fullmatch(freeze_id):
        return fail(f"冻结号应是八位日期（如 20261216；同一天第二次起 20261216-2），读到：{freeze_id}")
    fdir = DEPS_DIR / freeze_id
    if fdir.exists():
        return fail(f"{fdir} 已存在——一个冻结号只对应一套依赖，要换依赖就换新冻结号")
    try:
        fdir.mkdir(parents=True)
        for name, _ in LISTS:
            (fdir / f"{name}.txt").write_text(image_list(image, name), encoding="utf-8")
        for name in RECIPES:
            shutil.copyfile(APP_DIR / name, fdir / name)
        base_txt = [
            f"image: {image}",
            "id: " + run_docker(["image", "inspect", image, "--format", "{{.Id}}"],
                                f"读 {image} 的编号").strip(),
            "created: " + run_docker(["image", "inspect", image, "--format", "{{.Created}}"],
                                     f"读 {image} 的构建时刻").strip(),
            "python: " + run_docker(["run", "--rm", "--network", "none", "--entrypoint", "python3",
                                     image, "--version"], f"读 {image} 的 python 版本").strip(),
            "layers:",
        ]
        layers = run_docker(
            ["image", "inspect", image, "--format",
             "{{range .RootFS.Layers}}{{println .}}{{end}}"], f"读 {image} 的层清单")
        (fdir / "base.txt").write_text("\n".join(base_txt + layers.splitlines()) + "\n", encoding="utf-8")
    except GateError:
        shutil.rmtree(fdir, ignore_errors=True)  # 半截的冻结目录不留，免得下次被「已存在」拦住
        raise
    print(f"[deps-gate] 已冻结 {image} → {fdir}")
    for name, _ in LISTS:
        print(f"[deps-gate] {name}.txt：{len(frozen_lines(freeze_id, name))} 行")
    return 0


def diff_from_current(freeze_id: str) -> int:
    if not FREEZE_RE.fullmatch(freeze_id):
        return fail(f"冻结号应是八位日期（如 20261216；同一天第二次起 20261216-2），读到：{freeze_id}")
    old = freeze_id_of(read_base())
    for name, _ in LISTS:
        a, b = frozen_lines(old, name), frozen_lines(freeze_id, name)
        d = diff_lines(a, b)
        print(f"[deps-gate] {name}：{old} {len(a)} 行 → {freeze_id} {len(b)} 行，差异 {len(d)} 行")
        for ln in d:
            print("    " + ln)
    return 0


def main(argv: list) -> int:
    try:
        if len(argv) == 2 and argv[1] == "current":
            print(read_base())
            return 0
        if len(argv) == 3 and argv[1] == "check":
            rc, out = check(argv[2], read_base())
            print("\n".join(out))
            return rc
        if len(argv) == 4 and argv[1] == "record":
            return record(argv[2], argv[3])
        if len(argv) == 3 and argv[1] == "diff":
            return diff_from_current(argv[2])
        return fail("用法：current｜check <镜像>｜record <镜像> <冻结号>｜diff <冻结号>（详见文件头）")
    except GateError as exc:
        return fail(str(exc))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
