#!/usr/bin/env bash
# 一键生成样本、运行对账与双策略回放、执行验收测试。
set -euo pipefail
cd "$(dirname "$0")"

echo "==> [1/2] 运行配置对账全流程（生成样本 + 对账 + 回放 + 报告）"
python3 -m reconcile.cli all

echo
echo "==> [2/2] 运行 unittest 验收"
python3 -m unittest discover -s tests -v
