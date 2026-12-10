#!/bin/sh
# 重新生成 board/manifest.md5（install.sh 用它校验仓库文件是否完整）。
#
# 什么时候用：你改过 board/ 下的运行文件（index.html、tlu_*.py、regmap-*.json、
# 驱动源码）之后。改完跑一次，提交，板子上的 install.sh 就不会再报「文件不完整」。
#   bash board/make-manifest.sh
set -eu
cd "$(dirname "$0")"

FILES="index.html tlu_web.py tlu_hw.py tlu_wr.py tlu_regmap.py \
regmap-tlu.json regmap-wr.json driver/tlu_dma_cyclic.c driver/Makefile"

missing=
for f in $FILES; do
    [ -f "$f" ] || { echo "缺文件: $f" >&2; missing=1; }
done
[ -z "$missing" ] || exit 1

# md5sum 的输出就是 "hash  file"，和 dev/make_release.py 生成的格式一致
md5sum $FILES > manifest.md5
echo "已写入 $(pwd)/manifest.md5："
cat manifest.md5
