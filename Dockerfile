# syntax=docker/dockerfile:1
# tao v0.13 — 独立沙箱测试版（零碰宿主 herdr / 现役 NTD；UCC 工作环境全量只读搬入）
# v0.13：容器内 sops＋age 凭据保险箱、/share 内置 git 版本库（README 第二十四节）
# v0.17：apt 追加容器内轻量桌面（Xvnc＋fluxbox＋xterm＋中文字体＋自动化工具，README 第二十九节）
# v0.28（DEPS-2a，2026-12-16，J 定「测和装要统一」）：本文件只管「依赖底包＋源码」。依赖（python 基底、
#   系统包、sops／age、pip 包）在 Dockerfile.deps 里装一次、冻结成底包镜像（镜像名写在 deps/BASE，清单在
#   deps/<冻结号>/），不在这里重装——开发实例、产品镜像（Dockerfile.product、Dockerfile.product.tao 以本镜像
#   为基底）用的都是底包那一套依赖。上面 v0.13～v0.22 各条里讲依赖段的注释，随指令搬去了 Dockerfile.deps。
#   构建入口只有 scripts/build_dev_image.sh（先过 scripts/deps_gate.py 再 build；构建期不联网、不带代理）；
#   DEPS_BASE 由它传（--build-arg DEPS_BASE=<底包镜像>），这里不写默认值，免得与 deps/BASE 两处各说各的。
ARG DEPS_BASE
FROM ${DEPS_BASE}

COPY backend /app/backend
COPY sandbox /app/sandbox
COPY packs /app/packs
COPY frontend /app/frontend
COPY scripts /app/scripts
COPY bin /app/bin
RUN chmod +x /app/scripts/*.sh /app/bin/*

# DEV-TAO-1（2026-12-14 J 定：8410 开发实例与纯净 Tao 包保持一致）：开发镜像对齐
# Dockerfile.product.tao 的 tao 三件（只加文件，不设 STUDIO_ENGINE——产品镜像
# Dockerfile.product 以本镜像为基底且不设该变量，镜像层 ENV 会漏进下次产品构建、
# 把产品默认引擎改掉；开发容器的 STUDIO_ENGINE=tao 由 scripts/up.sh 运行时 -e 注入）。
#   tao-agent：musl 全静态（编译线 target-musl，宿主 glibc 产物进不了容器，见 tao-agent/）；
#   tao-msg 软链＝席位通信入口（tao-msg send/list＝tao-agent msg 子命令，T-RUST-7）；
#   tao-skills 五套 Tao 专属技能（tao_seat.sh 默认 --skills-dir /app/tao-skills；UX20-2b2 原生唯一）。
COPY tao-agent/target-musl/x86_64-unknown-linux-musl/release/tao-agent /usr/local/bin/tao-agent
RUN ln -s tao-agent /usr/local/bin/tao-msg
COPY tao-skills/ /app/tao-skills/

# v0.11：席位命令 bin/feishu 进 PATH
ENV PATH="/app/bin:$PATH"

EXPOSE 8410

CMD ["bash", "/app/scripts/entrypoint.sh"]
