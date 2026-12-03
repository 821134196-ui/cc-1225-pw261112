"""两种纠正策略。

- group_enforce（整组纠正）：把当前目标全量下发给组内每台主机的每个键，
  不读取例外、不区分采集完整度。代表“一刀切批量纠正”的基线做法。
- evidence_driven（按证据处理）：只把对账引擎产出的 corrective_actions 落成
  变更操作；确认的未授权偏离才写目标值，缺失证据只触发补采，
  例外冲突转人工，有效例外覆盖的键根本不进入写计划。
"""
from __future__ import annotations

from typing import Any

from .model import slug


def build_group_plan(bundle: dict[str, Any]) -> dict[str, Any]:
    """整组纠正计划：全主机 × 全键无条件 set 到当前目标。"""
    host_ids = [h["host_id"] for h in bundle["inventory"]]
    keys = [item["key"] for item in bundle["key_catalog"]]
    as_of = bundle["as_of_str"]

    # 每个键最后生效的修订，作为计划里的目标来源依据。
    revision_of_key: dict[str, str | None] = {}
    for key in keys:
        last_rev = None
        for rev in sorted(bundle["revisions"], key=lambda r: r["effective_at"]):
            if rev["effective_at"] <= as_of and key in rev.get("changes", {}):
                last_rev = rev["revision_id"]
        revision_of_key[key] = last_rev

    operations: list[dict[str, Any]] = []
    seq = 0
    for host_id in host_ids:
        for key in keys:
            seq += 1
            operations.append({
                "op_id": f"grp-{seq:03d}",
                "seq": seq,
                "wave": 1,
                "type": "set_config",
                "strategy": "group_enforce",
                "host_id": host_id,
                "key": key,
                "value": bundle["target"][key],
                "source": "target_current",
                "basis": {
                    "kind": "target_enforcement",
                    "target_revision_id": revision_of_key[key],
                    "rule": "fleet_wide_unconditional_set",
                },
            })

    return {
        "strategy": "group_enforce",
        "title": "整组纠正：对全组所有主机、所有配置项无条件下发当前目标",
        "as_of": as_of,
        "batch_id": "BATCH-GROUP-ENFORCE",
        "scope": {"host_ids": host_ids, "keys": keys},
        "policies": [
            "对组内全部主机执行全量目标下发（幂等 set）",
            "不查询临时例外记录，维护窗口内的授权值也会被覆盖",
            "不区分采样 ok/partial/failed；缺失键同样写入",
        ],
        "operation_count": len(operations),
        "operations": operations,
    }


def build_evidence_plan(decisions: list[dict[str, Any]]) -> dict[str, Any]:
    """按证据处理计划：直接由逐主机决策中的 corrective_actions 映射为操作。"""
    operations: list[dict[str, Any]] = []
    seq = 0
    action_type_counts: dict[str, int] = {}
    for decision in decisions:
        for action in decision["corrective_actions"]:
            seq += 1
            action_type_counts[action["type"]] = action_type_counts.get(action["type"], 0) + 1
            op = {
                "op_id": f"ev1-{seq:03d}",
                "seq": seq,
                "wave": 1,
                "strategy": "evidence_driven",
                **action,
            }
            # set_config 操作统一用 value 字段承载写入值，便于回放器消费。
            if op["type"] == "set_config":
                op["value"] = op.get("target")
            operations.append(op)

    return {
        "strategy": "evidence_driven",
        "title": "按证据处理：仅纠正有证据的未授权偏离；缺失先补采；有效例外不触碰",
        "as_of": decisions[0]["as_of"] if decisions else None,
        "batch_id": "BATCH-EVIDENCE-FIRST",
        "policies": [
            "仅对当前采样中“实测值与目标不一致且无有效例外覆盖”的键下发 set",
            "采集缺失 / 采集失败只生成 recollect，不猜测、不盲写",
            "有效例外（含授权值一致）覆盖的键不产生任何写操作",
            "例外授权值与实测冲突时生成 review_exception，交人工裁决，不自动覆盖",
            "到期例外不再保护偏离，按未授权偏离纠正",
            "未来才生效的例外不保护当前偏离",
        ],
        "action_type_counts": action_type_counts,
        "operation_count": len(operations),
        "operations": operations,
    }


def wave2_plan_from_decisions(wave_decisions: list[dict[str, Any]]) -> dict[str, Any]:
    """补采后第二轮对账产生的 set 操作（证据闭环的第二波）。"""
    operations: list[dict[str, Any]] = []
    seq = 0
    for decision in wave_decisions:
        for action in decision["corrective_actions"]:
            if action["type"] != "set_config":
                continue
            seq += 1
            operations.append({
                "op_id": f"ev2-{slug(decision['host_id'])}-{slug(action['key'])}",
                "seq": seq,
                "wave": 2,
                "strategy": "evidence_driven_recollect_loop",
                **action,
                "value": action.get("target"),
            })
    return {
        "strategy": "evidence_driven_wave2",
        "title": "补采完成后，对新证据确认的偏离进行第二波纠正",
        "operation_count": len(operations),
        "operations": operations,
    }
