#!/usr/bin/env bash
# product_env.sh — 命名单一真源加载器（README 四十二.5，RENAME-2a 立源）。
#
# 用法（在脚本里，APP_DIR 已按脚本自身位置定位仓库根）：
#     . "$APP_DIR/scripts/product_env.sh"
# 之后即可用 PRODUCT_* 变量（PRODUCT_SLUG、PRODUCT_IMAGE_DEV、PRODUCT_VOLUME_PREFIX……，
# 全集见仓库根 product.json，键名大写加 PRODUCT_ 前缀）。
#
# 口径：名字的值一律以仓库根 product.json 为唯一来源，本文件不含任何名字字面量；
# 按本文件自身位置定位 product.json，不依赖当前目录。改值归 RENAME-2b 班。

_product_env_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
eval "$(python3 "$_product_env_dir/product_info.py" --sh)"
unset _product_env_dir
