"""实际变更回放与安全不变量校验。

回放器把计划中的操作逐条应用到仿真主机状态（ground_truth 的深拷贝），
记录每条操作的 before/after、是否触及当前有效例外覆盖的键、是否改写了
例外授权值，产出 JSONL 事件流与最终状态。

证据策略额外模拟补采闭环：
1. 执行第一波 set/recollect/review；
2. 对 recollect 操作，用仿真真值回答“重新采集会看到什么”（可成功/仍失败）；
3. 用补采样本重新对账，把新确认的偏离作为第二波 set 执行；
4. 对最终状态做一次全量复验采集并再次对账，给出残余动作；
5. 校验不变量：证据计划不得改动任何有效例外覆盖的键，授权值必须保持。
"""
from __future__ import annotations

import copy
from datetime import timedelta
from typing import Any

from .model import parse_ts, iso_ts, values_equal
from .reconcile import (
    covering_exceptions,
    exception_window_state,
    reconcile_host,
)
from .strategies import wave2_plan_from_decisions

MISSING = object()


def _state_from_truth(truth: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {host_id: dict(info["config"]) for host_id, info in truth.items()}


def replay_plan(plan: dict[str, Any], initial_state: dict[str, dict[str, Any]],
                exceptions: list[dict[str, Any]], as_of: str,
                label: str, samples_by_host: dict[str, dict[str, Any]] | None = None,
                phase: int = 1) -> dict[str, Any]:
    """把一个计划回放（应用）到 initial_state 的副本上。"""
    as_of_dt = parse_ts(as_of)
    state = copy.deepcopy(initial_state)
    events: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    protected_touches: list[dict[str, Any]] = []
    granted_overwrites: list[dict[str, Any]] = []
    writes_without_evidence: list[dict[str, Any]] = []

    set_ops = changed_writes = unchanged_writes = 0

    for op in plan.get("operations", []):
        seq = op.get("seq")
        host_id = op["host_id"]
        op_type = op["type"]
        key = op.get("key")

        if op_type != "set_config":
            events.append({
                "phase": phase, "seq": seq, "op_id": op.get("op_id"),
                "type": op_type, "strategy": plan.get("strategy"),
                "host_id": host_id, "key": key,
                "detail": {k: op.get(k) for k in ("keys", "reason_code", "exception_id") if op.get(k) is not None},
            })
            continue

        set_ops += 1
        host_state = state.setdefault(host_id, {})
        before = host_state.get(key, MISSING)
        after = op["value"]
        changed = before is not MISSING and not values_equal(before, after)
        if changed:
            changed_writes += 1
        else:
            unchanged_writes += 1

        active_covers = [
            e for e in covering_exceptions(exceptions, host_id, key)
            if exception_window_state(e, as_of_dt) == "active"
        ]
        granted_match = None
        for exc in active_covers:
            granted = exc.get("granted", {}) or {}
            if key in granted:
                granted_match = granted[key]
                break

        evidence_present = None
        if samples_by_host is not None:
            sample = samples_by_host.get(host_id) or {}
            evidence_present = key in (sample.get("config") or {})

        event = {
            "phase": phase,
            "seq": seq,
            "op_id": op.get("op_id"),
            "type": "set_config",
            "strategy": plan.get("strategy"),
            "host_id": host_id,
            "key": key,
            "reason_code": op.get("reason_code"),
            "exception_id": op.get("exception_id"),
            "before": (None if before is MISSING else before),
            "after": after,
            "changed": changed,
            "active_exception_ids": [e["exception_id"] for e in active_covers],
            "touches_protected_key": bool(active_covers),
            "granted_value": granted_match,
            "overwrites_granted_value": bool(
                active_covers and changed and granted_match is not None
                and values_equal(before, granted_match)
            ),
            "sample_evidence_present": evidence_present,
        }
        events.append(event)

        # 实际应用变更（回放的“实际变更”落账）
        host_state[key] = after

        if active_covers and changed:
            protected_touches.append(event)
            violations.append({
                "violation_id": f"V-{len(violations) + 1:02d}",
                "op_id": op.get("op_id"),
                "host_id": host_id,
                "key": key,
                "before": event["before"],
                "after": after,
                "exception_ids": event["active_exception_ids"],
                "granted_values": {e["exception_id"]: (e.get("granted") or {}).get(key) for e in active_covers},
                "overwrites_granted_value": event["overwrites_granted_value"],
                "severity": "critical" if event["overwrites_granted_value"] else "high",
                "description": (
                    f"计划写入 {host_id}.{key}={after!r}，覆盖了有效例外 "
                    f"{','.join(event['active_exception_ids'])} 保护的当前值 {event['before']!r}"
                ),
            })
        if event["overwrites_granted_value"]:
            granted_overwrites.append(event)
        if evidence_present is False and changed:
            writes_without_evidence.append({
                "op_id": op.get("op_id"), "host_id": host_id, "key": key,
                "after": after,
                "note": "该键在当前采样中缺失，写入缺少直接观测证据",
            })

    return {
        "label": label,
        "strategy": plan.get("strategy"),
        "as_of": as_of,
        "events": events,
        "final_state": state,
        "stats": {
            "operations_total": len(plan.get("operations", [])),
            "set_ops": set_ops,
            "changed_writes": changed_writes,
            "unchanged_writes": unchanged_writes,
            "violation_count": len(violations),
            "protected_key_touches": len(protected_touches),
            "granted_value_overwrites": len(granted_overwrites),
            "writes_without_sample_evidence": len(writes_without_evidence),
        },
        "violations": violations,
        "protected_touches": protected_touches,
        "granted_overwrites": granted_overwrites,
        "writes_without_evidence": writes_without_evidence,
    }


def _post_verification_samples(final_state: dict[str, dict[str, Any]], bundle: dict[str, Any],
                               as_of: str, force_failed_hosts: set[str] | None = None) -> dict[str, dict[str, Any]]:
    """把回放后的仿真状态当作一次全量复验采集的结果。

    force_failed_hosts 中的主机复验仍失败（模拟采集通道未恢复）。
    """
    at = parse_ts(as_of) + timedelta(minutes=30)
    collected_at = iso_ts(at)
    force_failed_hosts = force_failed_hosts or set()
    samples: dict[str, dict[str, Any]] = {}
    for host in bundle["inventory"]:
        host_id = host["host_id"]
        if host_id in force_failed_hosts:
            samples[host_id] = {
                "host_id": host_id,
                "status": "failed",
                "collected_at": collected_at,
                "collector": "host-agent/2.4.1",
                "config": {},
                "missing_keys": [k["key"] for k in bundle["key_catalog"]],
                "collection_errors": [{
                    "scope": "host", "key": None, "code": "HOST_UNREACHABLE",
                    "message": "复验采集仍失败：agent 不可达",
                }],
                "verification_read": True,
            }
        else:
            samples[host_id] = {
                "host_id": host_id,
                "status": "ok",
                "collected_at": collected_at,
                "collector": "host-agent/2.4.1",
                "config": dict(final_state.get(host_id, {})),
                "missing_keys": [],
                "collection_errors": [],
                "verification_read": True,
            }
    return samples


def run_group_replay(bundle: dict[str, Any], group_plan: dict[str, Any]) -> dict[str, Any]:
    """整组纠正计划的单次回放 + 回放后复验对账。"""
    truth_state = _state_from_truth(bundle["truth"])
    replay = replay_plan(
        group_plan, truth_state, bundle["exceptions"], bundle["as_of_str"],
        label="group-enforce-replay", samples_by_host=bundle["samples_by_id"],
    )
    post_samples = _post_verification_samples(replay["final_state"], bundle, bundle["as_of_str"])
    post_decisions = [reconcile_host(h, post_samples[h["host_id"]], bundle) for h in bundle["inventory"]]
    post_residual = [
        {"host_id": d["host_id"], "classification": d["classification"],
         "needs_action": d["needs_action"],
         "actions": [{"type": a["type"], "key": a.get("key"), "reason_code": a["reason_code"]}
                     for a in d["corrective_actions"]]}
        for d in post_decisions if d["needs_action"]
    ]
    return {
        "replay": replay,
        "post_decisions": post_decisions,
        "post_residual": post_residual,
        "post_samples_note": "回放后以仿真最终状态做全量复验采集（评估器视角）",
    }


def run_evidence_loop(bundle: dict[str, Any], evidence_plan: dict[str, Any]) -> dict[str, Any]:
    """证据策略的完整闭环：第一波 → 补采模拟 → 第二波 → 复验 → 不变量。"""
    as_of = bundle["as_of_str"]
    truth_state = _state_from_truth(bundle["truth"])

    wave1 = replay_plan(
        evidence_plan, truth_state, bundle["exceptions"], as_of,
        label="evidence-wave1", samples_by_host=bundle["samples_by_id"], phase=1,
    )

    # ---- 补采阶段：对每个 recollect 操作模拟重新采集 ----
    recollect_ops = [op for op in evidence_plan["operations"] if op["type"] == "recollect"]
    recollect_log: list[dict[str, Any]] = []
    refreshed_samples: dict[str, dict[str, Any]] = {}
    still_failed: set[str] = set()

    for op in recollect_ops:
        host_id = op["host_id"]
        info = bundle["truth"][host_id]
        outcome = info.get("recollect_status") or "ok"
        requested_keys = op.get("keys") or [k["key"] for k in bundle["key_catalog"]]
        entry = {
            "op_id": op["op_id"], "host_id": host_id,
            "requested_keys": requested_keys, "simulated_outcome": outcome,
        }
        if outcome == "ok":
            # 补采发生在第一波变更之后：刷新样本反映回放后的仿真状态；
            # 请求的缺失键在第一波中均未被写入（证据计划不会对未知键发 set）。
            refreshed_config = dict(wave1["final_state"].get(host_id, info["config"]))
            refreshed_samples[host_id] = {
                "host_id": host_id,
                "status": "ok",
                "collected_at": bundle.get("recollect_at") or "2026-12-04T09:20:00Z",
                "collector": "host-agent/2.4.1(retry)",
                "config": refreshed_config,
                "missing_keys": [],
                "collection_errors": [],
                "refreshed_after_replay": True,
            }
            entry["revealed"] = {k: refreshed_config.get(k) for k in requested_keys if k in refreshed_config}
        else:
            still_failed.add(host_id)
            refreshed_samples[host_id] = {
                "host_id": host_id,
                "status": "failed",
                "collected_at": bundle.get("recollect_at") or "2026-12-04T09:20:00Z",
                "collector": "host-agent/2.4.1(retry)",
                "config": {},
                "missing_keys": [k["key"] for k in bundle["key_catalog"]],
                "collection_errors": [{
                    "scope": "host", "key": None, "code": "HOST_UNREACHABLE",
                    "message": "补采重试仍失败：agent 不可达",
                }],
                "refreshed_after_replay": True,
            }
            entry["error"] = "recollect still failed"
        recollect_log.append(entry)

    # ---- 用补采样本重新对账，生成第二波计划 ----
    wave2_decisions = [
        reconcile_host(bundle["inventory_by_id"][h], refreshed_samples[h], bundle)
        for h in refreshed_samples
    ]
    wave2_plan = wave2_plan_from_decisions(wave2_decisions)
    wave2 = replay_plan(
        wave2_plan, wave1["final_state"], bundle["exceptions"], as_of,
        label="evidence-wave2", samples_by_host=refreshed_samples, phase=2,
    )

    # 合并事件流（补采动作也作为非变更事件并入）
    recollect_events = [
        {"phase": 1, "seq": None, "op_id": e["op_id"], "type": "recollect",
         "strategy": "evidence_driven", "host_id": e["host_id"], "key": None,
         "detail": {"simulated_outcome": e["simulated_outcome"],
                    "requested_keys": e["requested_keys"]}}
        for e in recollect_log
    ]
    combined_events = wave1["events"] + recollect_events + wave2["events"]

    final_state = wave2["final_state"]

    # ---- 回放后全量复验 ----
    post_samples = _post_verification_samples(
        final_state, bundle, as_of, force_failed_hosts=still_failed
    )
    post_decisions = [reconcile_host(h, post_samples[h["host_id"]], bundle) for h in bundle["inventory"]]
    post_residual = [
        {"host_id": d["host_id"], "classification": d["classification"],
         "classification_label": d["classification_label"], "needs_action": d["needs_action"],
         "actions": [{"type": a["type"], "key": a.get("key"), "reason_code": a["reason_code"],
                      "exception_id": a.get("exception_id")}
                     for a in d["corrective_actions"]]}
        for d in post_decisions if d["needs_action"]
    ]

    # ---- 安全不变量：有效例外覆盖键在整个证据回放中不得被改动 ----
    initial_state = truth_state
    protected_key_changes: list[dict[str, Any]] = []
    granted_preservation: list[dict[str, Any]] = []
    as_of_dt = parse_ts(as_of)
    for exc in bundle["exceptions"]:
        if exception_window_state(exc, as_of_dt) != "active":
            continue
        for key in exc.get("keys", []):
            h = exc["host_id"]
            before = initial_state.get(h, {}).get(key, MISSING)
            after = final_state.get(h, {}).get(key, MISSING)
            changed = before is MISSING or after is MISSING or not values_equal(before, after)
            if changed:
                protected_key_changes.append({
                    "exception_id": exc["exception_id"], "host_id": h, "key": key,
                    "before": (None if before is MISSING else before),
                    "after": (None if after is MISSING else after),
                })
            granted = exc.get("granted", {}).get(key, MISSING)
            if granted is not MISSING and before is not MISSING and values_equal(before, granted):
                granted_preservation.append({
                    "exception_id": exc["exception_id"], "host_id": h, "key": key,
                    "granted": granted, "final": (None if after is MISSING else after),
                    "preserved": after is not MISSING and values_equal(after, granted),
                })

    total_violations = wave1["stats"]["violation_count"] + wave2["stats"]["violation_count"]
    invariants = {
        "evidence_plan_touches_active_exception_keys": total_violations,
        "protected_key_changes_during_replay": protected_key_changes,
        "granted_value_preservation": granted_preservation,
        "all_granted_conforming_exceptions_preserved": all(g["preserved"] for g in granted_preservation),
        "post_replay_residual_hosts": post_residual,
        "wave2_newly_confirmed_fixes": [
            {"host_id": e["host_id"], "key": e["key"], "before": e["before"], "after": e["after"]}
            for e in wave2["events"] if e["type"] == "set_config" and e["changed"]
        ],
    }

    return {
        "wave1": {k: v for k, v in wave1.items() if k != "events"},
        "wave1_events": wave1["events"],
        "recollect_log": recollect_log,
        "wave2_plan": wave2_plan,
        "wave2": {k: v for k, v in wave2.items() if k != "events"},
        "wave2_events": wave2["events"],
        "events": combined_events,
        "final_state": final_state,
        "post_decisions": post_decisions,
        "post_residual": post_residual,
        "invariants": invariants,
    }
