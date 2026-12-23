#!/usr/bin/env python3
"""windows/selfcheck.py — Windows 包脚本的静态自检（第 29 班线 B）。

只做文本级检查与 DRY_RUN 对账；DRY_RUN=1 的 run_product.sh 只打印、不执行，
所以本脚本全程不碰 docker。只用标准库。

用法：
    python3 windows/selfcheck.py                 # 检查仓库 windows/ 源文件
    python3 windows/selfcheck.py --package DIR   # 改检一个已组装的包目录
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

WINDOWS_DIR = Path(__file__).resolve().parent
REPO_DIR = WINDOWS_DIR.parent
BATS = {"install": "install.bat", "start": "start.bat",
        "stop": "stop.bat", "uninstall": "uninstall.bat"}
VALIDATE_SET_ITEMS = ["install", "start", "stop", "uninstall", "prereq"]
# 命名单一真源（README 四十二.5）：名字取自仓库根 product.json
_NAMES = json.loads((REPO_DIR / "product.json").read_text(encoding="utf-8"))
_IMG_LEGACY = _NAMES["image_product_legacy"]
CONTAINER_NAME = _IMG_LEGACY
IMAGE_PREFIX = CONTAINER_NAME + ":"

RUNARGS_RE = re.compile(r"\$RunArgs\s*=\s*@\((.*?)^\)", re.S | re.M)
LITERAL_RE = re.compile(r'"([^"]*)"')
IMAGENAME_RE = re.compile(r'\$ImageName\s*=\s*"([^"]+)"')
VALIDATESET_RE = re.compile(r"\[ValidateSet\(([^)]*)\)\]")
WSL_NAME_RE = re.compile(r'\$WslMsiName\s*=\s*"([^"]+)"')
DOCKER_NAME_RE = re.compile(r'\$DockerInstallerName\s*=\s*"([^"]+)"')
VERSION_SHAPE = r"^[0-9]+\.[0-9]+\.[0-9]+$"

# 前置件安装流程的关键字（两种模式都钉死）。
PREREQ_REQUIRED_TEXT = [
    "--accept-license",
    "--backend=wsl-2",
    "VirtualMachinePlatform",
    "/norestart",
    "docker.com/legal/docker-subscription-service-agreement",
]
# 旧的「去官网下载」硬停提示（现在改成自动装前置件）。
PREREQ_FORBIDDEN_TEXT = ["请先到 Docker Desktop 官网"]

problems = []


def fail(msg):
    problems.append(msg)
    print("FAIL: " + msg)


def ok(item):
    print("ok: " + item)


def is_ascii(data):
    return all(b < 128 for b in data)


def is_crlf(data):
    return b"\n" in data and data.count(b"\n") == data.count(b"\r\n")


def has_bom(data):
    return data.startswith(b"\xef\xbb\xbf")


def check_bat_files(base, tag):
    """四个 bat：纯 ASCII、CRLF、各自调用 studio.ps1 的对应子命令。"""
    for sub, fname in BATS.items():
        p = base / fname
        if not p.is_file():
            fail(f"{tag}/{fname}: 文件不存在")
            continue
        data = p.read_bytes()
        label = f"{tag}/{fname}"
        if is_ascii(data):
            ok(f"{label}: 纯 ASCII")
        else:
            fail(f"{label}: 含非 ASCII 字节（bat 必须纯 ASCII，中文只能放 ps1/txt）")
        if is_crlf(data):
            ok(f"{label}: CRLF 换行")
        else:
            fail(f"{label}: 不是 CRLF 换行")
        text = data.decode("ascii", errors="replace")
        if ("powershell -NoProfile -ExecutionPolicy Bypass -File" in text
                and f'studio.ps1" {sub}' in text):
            ok(f"{label}: 垫片调用 studio.ps1 {sub}")
        else:
            fail(f"{label}: 未按垫片格式调用 studio.ps1 的 {sub} 子命令")


def check_ps1_encoding(base, tag):
    """studio.ps1：UTF-8 带 BOM、CRLF；返回解码后的文本，坏则返回 None。"""
    p = base / "studio.ps1"
    if not p.is_file():
        fail(f"{tag}/studio.ps1: 文件不存在")
        return None
    data = p.read_bytes()
    label = f"{tag}/studio.ps1"
    if has_bom(data):
        ok(f"{label}: UTF-8 带 BOM")
    else:
        fail(f"{label}: 没有 UTF-8 BOM（PowerShell 5.1 会按 GBK 读，中文全乱）")
    if not is_crlf(data):
        fail(f"{label}: 不是 CRLF 换行")
    else:
        ok(f"{label}: CRLF 换行")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        fail(f"{label}: 不是合法 UTF-8（{e}）")
        return None


def check_readme_txt(base, tag):
    """使用说明.txt：UTF-8 带 BOM、CRLF。"""
    p = base / "使用说明.txt"
    if not p.is_file():
        fail(f"{tag}/使用说明.txt: 文件不存在")
        return
    data = p.read_bytes()
    label = f"{tag}/使用说明.txt"
    if has_bom(data):
        ok(f"{label}: UTF-8 带 BOM")
    else:
        fail(f"{label}: 没有 UTF-8 BOM")
    if is_crlf(data):
        ok(f"{label}: CRLF 换行")
    else:
        fail(f"{label}: 不是 CRLF 换行")


def check_validate_set(text):
    m = VALIDATESET_RE.search(text)
    items = re.findall(r'"([^"]+)"', m.group(1)) if m else []
    if sorted(items) == sorted(VALIDATE_SET_ITEMS):
        ok("studio.ps1: param ValidateSet 收 install|start|stop|uninstall|prereq")
    else:
        fail("studio.ps1: ValidateSet 应收 install|start|stop|uninstall|prereq，"
             f"实际 {items}")


def check_version_placeholder_source(text):
    n = text.count("__VERSION__")
    if n == 1:
        ok("studio.ps1: __VERSION__ 恰好出现 1 次")
    else:
        fail(f"studio.ps1: __VERSION__ 出现 {n} 次（源文件应恰好 1 次）")


def extract_runargs(text):
    """取出 $RunArgs = @( … ) 里的字符串字面量（按顺序）。"""
    m = RUNARGS_RE.search(text)
    if not m:
        return None
    return LITERAL_RE.findall(m.group(1))


def extract_image_name(text):
    m = IMAGENAME_RE.search(text)
    return m.group(1) if m else None


def dry_run_baseline():
    """DRY_RUN=1 bash scripts/run_product.sh up 的 docker run 行（只打印、不执行）。"""
    env = dict(os.environ)
    env["DRY_RUN"] = "1"
    for k in [k for k in list(env) if k.startswith("STUDIO_")]:
        env.pop(k)
    try:
        r = subprocess.run(
            ["bash", str(REPO_DIR / "scripts" / "run_product.sh"), "up"],
            cwd=str(REPO_DIR), capture_output=True, text=True,
            timeout=120, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"跑 DRY_RUN=1 scripts/run_product.sh up 失败：{e}"
    if r.returncode != 0:
        return None, (f"DRY_RUN=1 scripts/run_product.sh up 退出码 {r.returncode}："
                      f"{r.stderr.strip()[:300]}")
    for line in r.stdout.splitlines():
        if line.startswith("docker run "):
            return line, None
    return None, "DRY_RUN 输出里没有 docker run 行"


def check_docker_args(ps1_text, tag, mode):
    """docker 参数对账：RunArgs＋镜像名 对 DRY_RUN 的 docker run 命令逐个比对。

    从容器名之后到镜像名之前必须一致，只允许一处已知差异：
    端口发布——服务器 -p 8410:8410，Windows 包 -p 127.0.0.1:8410:8410。
    """
    line, err = dry_run_baseline()
    if err:
        fail(f"{tag}: {err}")
        return
    tokens = shlex.split(line)
    if tokens[:2] != ["docker", "run"]:
        fail(f"{tag}: DRY_RUN 的 docker run 行不对：{line[:120]}")
        return
    server = tokens[1:]  # 去掉 "docker"，保留 "run" 起——与 RunArgs（run -d …）逐位对齐

    runargs = extract_runargs(ps1_text)
    if runargs is None:
        fail(f"{tag}: studio.ps1 里找不到 $RunArgs = @( … ) 数组（参数须写成单个数组字面量）")
        return
    image_literal = extract_image_name(ps1_text)
    if not image_literal:
        fail(f"{tag}: studio.ps1 里找不到 $ImageName = \"…\" 赋值")
        return
    ps1 = runargs + [image_literal]

    if len(ps1) != len(server):
        fail(f"{tag}: docker run 参数个数不一致：服务器侧 {len(server)} 个，"
             f"studio.ps1 侧 {len(ps1)} 个")
        return

    # 镜像名：源码模式把占位符视作匹配任意版本；包模式要求逐字相等。
    if server[-1].startswith(IMAGE_PREFIX):
        if mode == "source":
            if ps1[-1].split(":")[0] == CONTAINER_NAME:
                ps1[-1] = server[-1]
        elif ps1[-1] != server[-1]:
            pass  # 留给下面的逐项比对报错

    diffs = [(i, a, b) for i, (a, b) in enumerate(zip(server, ps1)) if a != b]
    if not diffs:
        ok(f"{tag}: docker 参数对账——{len(server)} 个参数全部一致")
        return
    if len(diffs) == 1:
        i, a, b = diffs[0]
        if i > 0 and server[i - 1] == "-p" and ps1[i - 1] == "-p":
            m = re.fullmatch(r"127\.0\.0\.1:(\d+):(\d+)", b)
            if (m and m.group(1) == "8410" and m.group(2) == "8410"
                    and a == "8410:8410"):
                ok(f"{tag}: docker 参数对账——仅一处已知差异"
                   "（端口发布 127.0.0.1:8410:8410，只绑本机回环）")
                return
    fail(f"{tag}: docker 参数对账不符（{len(diffs)} 处差异）：")
    for i, a, b in diffs:
        fail(f"    第 {i} 个参数：服务器 {a!r} vs studio.ps1 {b!r}")


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_sums(path):
    """读 SHA256SUMS，返回 相对路径 → sha256（小写）。文件不在就返回空表。

    SHA256SUMS 现在有多行（镜像包＋两个前置件安装包），各按自己的相对路径取记录。
    """
    result = {}
    if not path.is_file():
        return result
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            rel = parts[1].strip().lstrip("*")
            result[rel] = parts[0].lower()
    return result


def check_package_image(pkg, version):
    """有镜像包时现算 sha256 对 SHA256SUMS。"""
    tar_rel = f"image/{_IMG_LEGACY}-{version}.tar.gz"
    tar = pkg / tar_rel
    sums = pkg / "SHA256SUMS"
    if not tar.is_file():
        print(f"跳过: 包里没有镜像包 {tar_rel}（--no-image 组装的包）")
        return
    if not sums.is_file():
        fail("包里有镜像包但没有 SHA256SUMS")
        return
    actual = sha256_of(tar)
    expected = read_sums(sums).get(tar_rel)
    if expected is None:
        fail(f"SHA256SUMS 里没有 {tar_rel} 的记录")
    elif actual != expected:
        fail(f"镜像包 sha256 不符：现算 {actual}，SHA256SUMS 记 {expected}")
    else:
        ok(f"镜像包 sha256 对上 SHA256SUMS（{actual[:12]}…）")


def check_prereq_source(base, tag):
    """源模式：windows/prereq/manifest.json 在就逐项核文件在、字节数、sha256。

    manifest.json 不在＝前置件安装包没取回来，记一条 FAIL 让队长知道要先跑
    scripts/fetch_prereq.sh；其余检查照常跑完。
    """
    manifest_path = base / "prereq" / "manifest.json"
    if not manifest_path.is_file():
        fail("前置件安装包未就绪：先跑 bash scripts/fetch_prereq.sh")
        return
    try:
        items = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        fail(f"windows/prereq/manifest.json 读不了：{e}")
        return
    if not isinstance(items, list) or not items:
        fail("windows/prereq/manifest.json 不是非空的清单数组")
        return
    for item in items:
        if not isinstance(item, dict):
            fail("windows/prereq/manifest.json 里有一项不是对象")
            continue
        name = item.get("filename")
        if not name:
            fail("windows/prereq/manifest.json 里有一项没有 filename")
            continue
        p = base / "prereq" / name
        if not p.is_file():
            fail(f"前置件安装包缺失：windows/prereq/{name}")
            continue
        size = p.stat().st_size
        want_size = item.get("size")
        if want_size is not None and size != want_size:
            fail(f"前置件字节数不符：windows/prereq/{name}"
                 f"（清单 {want_size}，实际 {size}）")
            continue
        want_sha = (item.get("sha256") or "").lower()
        if not want_sha:
            fail(f"windows/prereq/manifest.json 里 {name} 没有 sha256")
            continue
        actual = sha256_of(p)
        if actual != want_sha:
            fail(f"前置件 sha256 不符：windows/prereq/{name}"
                 f"（清单 {want_sha}，实际 {actual}）")
        else:
            ok(f"前置件 {name}：字节数与 sha256 对上 manifest.json（{actual[:12]}…）")


def check_prereq_package(base, tag, ps1_text):
    """包模式：prereq/ 下 studio.ps1 两个常量所指的文件在、sha256 对 SHA256SUMS。"""
    names = []
    for rx, label in ((WSL_NAME_RE, "$WslMsiName"),
                      (DOCKER_NAME_RE, "$DockerInstallerName")):
        m = rx.search(ps1_text or "")
        if not m:
            fail(f"{tag}/studio.ps1: 找不到常量 {label}")
            return
        names.append(m.group(1))
    sums = read_sums(base / "SHA256SUMS")
    for name in names:
        rel = "prereq/" + name
        p = base / "prereq" / name
        if not p.is_file():
            fail(f"{tag}/{rel}: 文件不存在（包里缺前置件安装包）")
            continue
        expected = sums.get(rel)
        if expected is None:
            fail(f"{tag}/SHA256SUMS 里没有 {rel} 的记录")
            continue
        actual = sha256_of(p)
        if actual != expected:
            fail(f"{tag}/{rel} sha256 不符：现算 {actual}，SHA256SUMS 记 {expected}")
        else:
            ok(f"{tag}/{rel}: sha256 对上 SHA256SUMS（{actual[:12]}…）")


def check_prereq_text(ps1_text, tag):
    """文本钉死：前置件安装流程的关键字都在，旧的「去官网下载」硬停提示不在。"""
    if ps1_text is None:
        return
    for s in PREREQ_REQUIRED_TEXT:
        if s in ps1_text:
            ok(f"{tag}/studio.ps1: 含「{s}」")
        else:
            fail(f"{tag}/studio.ps1: 缺「{s}」")
    for s in PREREQ_FORBIDDEN_TEXT:
        if s in ps1_text:
            fail(f"{tag}/studio.ps1: 还有「{s}」的旧提示（应改成自动装前置件）")
        else:
            ok(f"{tag}/studio.ps1: 已无「{s}」")


def check_rework(base, tag, ps1_text):
    """第 29 班补做新增四项：无条件 pause、就绪判定等应用应答、
    未装镜像的中文提示、导出脚本的版本形状校验。源模式与包模式都查。"""
    # ① stop.bat / uninstall.bat 有一行不以 if 开头的 pause（成功也要按键才关窗）
    for sub in ("stop", "uninstall"):
        p = base / BATS[sub]
        if not p.is_file():
            fail(f"{tag}/{BATS[sub]}: 文件不存在（查无条件 pause 失败）")
            continue
        lines = [ln.strip() for ln in
                 p.read_bytes().decode("ascii", errors="replace").splitlines()]
        if "pause" in lines:
            ok(f"{tag}/{BATS[sub]}: 有无条件 pause（成功也按键才关窗）")
        else:
            fail(f"{tag}/{BATS[sub]}: 没有独占一行的无条件 pause（成功后窗口会闪退）")
    if ps1_text is not None:
        # ② 就绪判定等 /api/health 真应答、不走系统代理，且不再用 Test-NetConnection 判端口
        if "/api/health" in ps1_text and "$req.Proxy = $null" in ps1_text:
            ok(f"{tag}/studio.ps1: 就绪判定等 /api/health 应答且不走系统代理")
        else:
            fail(f"{tag}/studio.ps1: 缺 /api/health 或 $req.Proxy = $null（就绪判定没等应用应答）")
        if "Test-NetConnection" in ps1_text:
            fail(f"{tag}/studio.ps1: 仍在用 Test-NetConnection 判端口（只判端口通、不判应用）")
        else:
            ok(f"{tag}/studio.ps1: 已无 Test-NetConnection")
        # ③ 镜像还没导入就启动时有中文提示
        if "请先双击 install.bat" in ps1_text:
            ok(f"{tag}/studio.ps1: 镜像未导入时有「请先双击 install.bat」提示")
        else:
            fail(f"{tag}/studio.ps1: 缺「请先双击 install.bat」提示")
    # ④ export_windows.sh 有版本形状校验（写死本班实际用的 bash 正则写法，非永远为真）
    sh_path = REPO_DIR / "scripts" / "export_windows.sh"
    if sh_path.is_file():
        sh_text = sh_path.read_text(encoding="utf-8")
        if VERSION_SHAPE in sh_text:
            ok(f"{tag}: export_windows.sh 含版本形状校验（bash 正则 {VERSION_SHAPE}）")
        else:
            fail(f"{tag}: export_windows.sh 缺版本形状校验（应含 bash 正则 {VERSION_SHAPE}）")
    else:
        fail(f"{tag}: 找不到 {sh_path}（版本形状校验没法查）")


def check_source():
    tag = "windows"
    check_bat_files(WINDOWS_DIR, tag)
    ps1_text = check_ps1_encoding(WINDOWS_DIR, tag)
    check_readme_txt(WINDOWS_DIR, tag)
    if ps1_text is None:
        return
    check_validate_set(ps1_text)
    check_version_placeholder_source(ps1_text)
    image_literal = extract_image_name(ps1_text)
    if image_literal is not None and image_literal != f"{IMAGE_PREFIX}__VERSION__":
        fail(f"studio.ps1: $ImageName 应写成 {IMAGE_PREFIX}__VERSION__，"
             f"实际 {image_literal!r}")
    elif image_literal is not None:
        ok(f"studio.ps1: 镜像名写成 {IMAGE_PREFIX}__VERSION__")
    check_docker_args(ps1_text, tag, "source")
    check_rework(WINDOWS_DIR, tag, ps1_text)
    check_prereq_text(ps1_text, tag)
    check_prereq_source(WINDOWS_DIR, tag)


def check_package(pkg):
    pkg = Path(pkg)
    if not pkg.is_dir():
        fail(f"包目录不存在：{pkg}")
        return
    tag = "package"
    version = (REPO_DIR / "VERSION").read_text(encoding="utf-8").strip()
    check_bat_files(pkg, tag)
    ps1_text = check_ps1_encoding(pkg, tag)
    check_readme_txt(pkg, tag)
    if ps1_text is None:
        return
    n = ps1_text.count("__VERSION__")
    if n == 0:
        ok("package/studio.ps1: 已无 __VERSION__ 占位符")
    else:
        fail(f"package/studio.ps1: 还有 {n} 处 __VERSION__ 占位符（组包时应全部替换）")
    image_literal = extract_image_name(ps1_text)
    expect_image = f"{IMAGE_PREFIX}{version}"
    if image_literal == expect_image:
        ok(f"package/studio.ps1: 镜像名＝{expect_image}（与仓库 VERSION 一致）")
    else:
        fail(f"package/studio.ps1: 镜像名应为 {expect_image}，实际 {image_literal!r}")
    check_docker_args(ps1_text, tag, "package")
    check_rework(pkg, tag, ps1_text)
    check_prereq_text(ps1_text, tag)
    check_prereq_package(pkg, tag, ps1_text)
    check_package_image(pkg, version)


def main():
    ap = argparse.ArgumentParser(description="Windows 包脚本静态自检（不碰 docker）")
    ap.add_argument("--package", metavar="DIR",
                    help="改检一个已组装的包目录（默认检查仓库 windows/ 源文件）")
    args = ap.parse_args()
    if args.package:
        check_package(args.package)
    else:
        check_source()
    print()
    if problems:
        print(f"自检不过：{len(problems)} 处不符（见上）。")
        sys.exit(1)
    print("自检全过。")


if __name__ == "__main__":
    main()
