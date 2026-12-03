"""命令行入口。

用法：
    python -m reconcile.cli            # 等价于 all：生成样本 + 全流程 + 报告
    python -m reconcile.cli generate   # 只生成本地样本
    python -m reconcile.cli run        # 用已有样本运行对账/回放/报告
    python -m reconcile.cli all        # 显式全流程（样本缺失时自动生成）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .generate import SEED_DEFAULT, generate_sample
from .pipeline import run_pipeline


def _print_summary(result: dict) -> None:
    stats = result["stats"]
    print("=" * 72)
    print(f"配置对账完成  as_of={result['as_of']}")
    print("-" * 72)
    print(f"主机 {stats['hosts_total']} 台 | 需要动作 {stats['hosts_needing_action']} | "
          f"无需动作 {stats['hosts_no_action']}")
    print(f"分类分布: {stats['by_classification']}")
    print(f"动作分布: {stats['action_counts']}")
    print("-" * 72)
    for d in result["decisions"]:
        flag = "动作" if d["needs_action"] else "无动作"
        acts = ",".join(
            f"{a['type']}:{a.get('key') or ('host' if not a.get('key') else a.get('key'))}"
            for a in d["corrective_actions"]
        ) or "-"
        print(f"  [{flag}] {d['host_id']:<10} {d['classification_label']:<18} {acts}")
    print("-" * 72)
    for chk in result["checks"]:
        mark = "PASS" if chk["passed"] else "FAIL"
        print(f"  [{mark}] {chk['name']} — {chk['detail']}")
    print("-" * 72)
    print(f"全部验收检查通过: {result['all_checks_passed']}")
    for key, path in result.get("artifact_paths", {}).items():
        print(f"  产物 {key}: {path}")
    print("=" * 72)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m reconcile.cli",
        description="配置对账工具：目标状态 × 主机采样 × 临时例外 → 逐主机动作依据 + 变更回放校验",
    )
    parser.add_argument("command", nargs="?", default="all",
                        choices=["all", "generate", "run"],
                        help="all=生成并运行（默认）；generate=仅生成样本；run=仅分析已有样本")
    parser.add_argument("--data-dir", default="data/sample", help="样本/证据目录（默认 data/sample）")
    parser.add_argument("--out-dir", default="out", help="报告与回放产物目录（默认 out）")
    parser.add_argument("--as-of", default=None, help="对账基准时间 ISO-8601（默认取 manifest）")
    parser.add_argument("--seed", type=int, default=SEED_DEFAULT, help="样本生成随机种子")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir)

    if args.command == "generate":
        manifest = generate_sample(data_dir, seed=args.seed)
        print(f"样本已生成到 {data_dir.resolve()}（seed={args.seed}，"
              f"场景 {len(manifest['scenarios'])} 个主机）")
        for sc in manifest["scenarios"]:
            print(f"  - {sc['host_id']:<10} {', '.join(sc['tags'])}")
        return 0

    generate_first = args.command == "all"
    result = run_pipeline(
        data_dir=data_dir,
        out_dir=out_dir,
        as_of=args.as_of,
        generate_first=generate_first,
        seed=args.seed,
    )
    _print_summary(result)
    return 0 if result["all_checks_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
