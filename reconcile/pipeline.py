"""端到端编排：装载本地样本 → 对账 → 两种计划 → 双策略回放 → 自检 → 落盘报告。"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .generate import AS_OF, RECOLLECT_AT, generate_sample
from .model import load_json, parse_ts
from .reconcile import reconcile_bundle, reconcile_at
from .strategies import build_group_plan, build_evidence_plan
from .replay import run_group_replay, run_evidence_loop
from .report import write_outputs


def load_bundle(data_dir: str | Path, as_of: str | None = None) -> dict[str, Any]:
    data_dir = Path(data_dir)
    inventory_doc = load_json(data_dir / "inventory.json")
    target_doc = load_json(data_dir / "target_state.json")
    exceptions_doc = load_json(data_dir / "exceptions.json")
    samples_doc = load_json(data_dir / "samples.json")
    truth_doc = load_json(data_dir / "ground_truth.json")
    manifest = load_json(data_dir / "manifest.json")

    as_of_str = as_of or manifest.get("as_of") or AS_OF
    inventory = inventory_doc["hosts"]
    samples_by_id = {s["host_id"]: s for s in samples_doc["hosts"]}
    truth = truth_doc["hosts"]

    missing = [h["host_id"] for h in inventory if h["host_id"] not in samples_by_id]
    if missing:
        raise ValueError(f"samples.json 缺少主机采样: {missing}")
    missing_truth = [h["host_id"] for h in inventory if h["host_id"] not in truth]
    if missing_truth:
        raise ValueError(f"ground_truth.json 缺少仿真真值: {missing_truth}")

    return {
        "data_dir": data_dir,
        "manifest": manifest,
        "seed": manifest.get("seed"),
        "batch_collected_at": samples_doc.get("batch_collected_at"),
        "recollect_at": RECOLLECT_AT,
        "inventory": inventory,
        "inventory_by_id": {h["host_id"]: h for h in inventory},
        "key_catalog": target_doc["key_catalog"],
        "revisions": target_doc["revisions"],
        "exceptions": exceptions_doc["exceptions"],
        "samples_doc": samples_doc,
        "samples_by_id": samples_by_id,
        "truth": truth,
        "as_of_str": as_of_str,
        "as_of_dt": parse_ts(as_of_str),
    }


def check_expectations(bundle: dict[str, Any], decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 manifest 中每场景的预期判定与引擎实际结果逐项核对。"""
    by_id = {d["host_id"]: d for d in decisions}
    checks: list[dict[str, Any]] = []
    for sc in bundle["manifest"].get("scenarios", []):
        host_id = sc["host_id"]
        exp = sc["expect"]
        d = by_id[host_id]
        mismatches: list[str] = []

        if d["needs_action"] != exp["needs_action"]:
            mismatches.append(f"needs_action 实际={d['needs_action']} 预期={exp['needs_action']}")
        if d["classification"] != exp["classification"]:
            mismatches.append(f"classification 实际={d['classification']} 预期={exp['classification']}")

        set_keys = sorted(
            a["key"] for a in d["corrective_actions"] if a["type"] == "set_config"
        )
        exp_set = sorted(exp.get("set_keys", []))
        if set_keys != exp_set:
            mismatches.append(f"set_keys 实际={set_keys} 预期={exp_set}")

        has_recollect = any(a["type"] == "recollect" for a in d["corrective_actions"])
        if has_recollect != bool(exp.get("recollect", False)):
            mismatches.append(f"recollect 实际={has_recollect} 预期={exp.get('recollect')}")

        has_review = any(a["type"] == "review_exception" for a in d["corrective_actions"])
        if has_review != bool(exp.get("review", False)):
            mismatches.append(f"review 实际={has_review} 预期={exp.get('review')}")

        unknown_keys = sorted(
            kr["key"] for kr in d["key_results"] if kr["state"] == "unknown"
        )
        exp_unknown = sorted(exp.get("unknown_keys", []))
        if exp_unknown and unknown_keys != exp_unknown:
            mismatches.append(f"unknown_keys 实际={unknown_keys} 预期={exp_unknown}")

        protected = sorted(
            kr["key"] for kr in d["key_results"]
            if kr["state"] in ("authorized_drift", "exception_grant_mismatch")
        )
        exp_protected = sorted(exp.get("protected_keys", []))
        if exp_protected and protected != exp_protected:
            mismatches.append(f"protected_keys 实际={protected} 预期={exp_protected}")

        if exp.get("watch_exception"):
            adv_ids = {a["exception_id"] for a in d["advisories"]}
            if exp["watch_exception"] not in adv_ids:
                mismatches.append(f"watch_exception 实际={sorted(adv_ids)} 预期包含={exp['watch_exception']}")

        checks.append({
            "host_id": host_id,
            "tags": sc["tags"],
            "expect": exp,
            "passed": not mismatches,
            "mismatches": mismatches,
        })
    return checks


def run_time_travel(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    results = []
    for spec in bundle["manifest"].get("time_travel_checks", []):
        at = spec["at"]
        actual = reconcile_at(bundle, at)
        by_id = {r["host_id"]: r for r in actual}
        passed = True
        details = []
        for host_id in spec["expect_hosts"]:
            r = by_id.get(host_id)
            ok = bool(r and r["needs_action"])
            # 到期翻转必须给出 EXPIRED 原因的 set 动作
            expired_set = any(
                x["type"] == "set_config" and x["reason_code"] == "DRIFT_EXCEPTION_EXPIRED"
                for x in (r["actions"] if r else [])
            )
            ok = ok and expired_set
            passed = passed and ok
            details.append(r)
        results.append({
            "at": at,
            "note": spec.get("note"),
            "expect_hosts": spec["expect_hosts"],
            "passed": passed,
            "actual": details,
        })
    return results


def _count_missing_key_ops(group_plan: dict[str, Any], bundle: dict[str, Any]) -> int:
    count = 0
    for op in group_plan["operations"]:
        sample = bundle["samples_by_id"].get(op["host_id"]) or {}
        if op["key"] not in (sample.get("config") or {}):
            count += 1
    return count


def run_pipeline(data_dir: str | Path = "data/sample", out_dir: str | Path = "out",
                 as_of: str | None = None, generate_first: bool = False,
                 seed: int = generate_sample.__defaults__[0]) -> dict[str, Any]:
    data_dir = Path(data_dir)
    out_dir = Path(out_dir)
    if generate_first or not (data_dir / "manifest.json").exists():
        generate_sample(data_dir, seed=seed)

    bundle = load_bundle(data_dir, as_of=as_of)
    decisions = reconcile_bundle(bundle)

    group_plan = build_group_plan(bundle)
    evidence_plan = build_evidence_plan(decisions)

    group_out = run_group_replay(bundle, group_plan)
    evidence_loop = run_evidence_loop(bundle, evidence_plan)

    g_rep = group_out["replay"]
    e_inv = evidence_loop["invariants"]
    e_wave1_stats = evidence_loop["wave1"]["stats"]
    e_wave2_stats = evidence_loop["wave2"]["stats"]

    # 证据策略跨波次汇总
    e_set_total = e_wave1_stats["set_ops"] + e_wave2_stats["set_ops"]
    e_changed_total = e_wave1_stats["changed_writes"] + e_wave2_stats["changed_writes"]
    e_violation_total = e_wave1_stats["violation_count"] + e_wave2_stats["violation_count"]
    e_granted_total = e_wave1_stats["granted_value_overwrites"] + e_wave2_stats["granted_value_overwrites"]
    e_no_evidence_total = (
        e_wave1_stats["writes_without_sample_evidence"]
        + e_wave2_stats["writes_without_sample_evidence"]
    )
    e_recollect_count = sum(1 for op in evidence_plan["operations"] if op["type"] == "recollect")
    e_review_count = sum(1 for op in evidence_plan["operations"] if op["type"] == "review_exception")

    comparison = {
        "metrics": {
            "group_operations": group_plan["operation_count"],
            "evidence_operations_wave1": evidence_plan["operation_count"],
            "evidence_wave2_operations": evidence_loop["wave2_plan"]["operation_count"],
        },
        "group": {
            "plan_operation_count": group_plan["operation_count"],
            "replay_stats": g_rep["stats"],
            "violations": g_rep["violations"],
            "protected_touches": g_rep["protected_touches"],
            "granted_overwrites": g_rep["granted_overwrites"],
            "writes_without_evidence": g_rep["writes_without_evidence"],
            "ops_on_missing_keys": _count_missing_key_ops(group_plan, bundle),
            "post_residual": group_out["post_residual"],
            "replay": g_rep,
        },
        "evidence": {
            "plan_operation_count": evidence_plan["operation_count"],
            "recollect_count": e_recollect_count,
            "review_count": e_review_count,
            "wave1_set_events": [e for e in evidence_loop["wave1_events"] if e["type"] == "set_config"],
            "recollect_log": evidence_loop["recollect_log"],
            "wave2_plan": evidence_loop["wave2_plan"],
            "total_replay_stats": {
                "set_ops_total": e_set_total,
                "changed_writes_total": e_changed_total,
                "violation_count": e_violation_total,
                "granted_value_overwrites_total": e_granted_total,
                "writes_without_evidence_total": e_no_evidence_total,
            },
            "post_residual": e_inv["post_replay_residual_hosts"],
            "loop": evidence_loop,
        },
        "acceptance": {
            "evidence_zero_exception_violations": e_violation_total == 0
            and not e_inv["protected_key_changes_during_replay"],
            "evidence_grants_preserved": e_inv["all_granted_conforming_exceptions_preserved"],
            "group_violations_detected": g_rep["stats"]["violation_count"] >= 4,
            "group_violation_exception_ids": sorted({
                eid for v in g_rep["violations"] for eid in v["exception_ids"]
            }),
        },
    }

    expectation_checks = check_expectations(bundle, decisions)
    time_travel = run_time_travel(bundle)

    # ---- 顶层验收检查（报告与测试共用）----
    checks: list[dict[str, Any]] = []
    exp_passed = all(c["passed"] for c in expectation_checks)
    checks.append({
        "id": "scenario_expectations",
        "name": "16 个场景的预期判定全部与引擎一致",
        "passed": exp_passed,
        "detail": f"{sum(1 for c in expectation_checks if c['passed'])}/{len(expectation_checks)} 通过",
    })
    checks.append({
        "id": "missing_evidence_not_recovered",
        "name": "采集缺失/失败主机均未被判定合规，且都生成补采动作",
        "passed": all(
            d["needs_action"]
            and any(a["type"] == "recollect" for a in d["corrective_actions"])
            for d in decisions if any(kr["state"] == "unknown" for kr in d["key_results"])
        ),
        "detail": "cache-01 / cache-02 / cache-03 的未知键保持 unknown 并触发 recollect",
    })
    checks.append({
        "id": "evidence_plan_no_exception_overwrite",
        "name": "按证据处理的全部回放写入均未触及有效例外保护键",
        "passed": comparison["acceptance"]["evidence_zero_exception_violations"],
        "detail": f"证据策略违规写入 {e_violation_total} 处；保护键状态变化 "
                  f"{len(e_inv['protected_key_changes_during_replay'])} 处",
    })
    checks.append({
        "id": "evidence_grants_preserved",
        "name": "回放后所有与授权值一致的有效例外仍保持授权值",
        "passed": comparison["acceptance"]["evidence_grants_preserved"],
        "detail": "；".join(
            f"{g['exception_id']}.{g['key']}={g['final']!r}保持"
            for g in e_inv["granted_value_preservation"]
        ),
    })
    expected_group_ids = {"EX-MAINT-071", "EX-MAINT-074", "EX-MAINT-075", "EX-MAINT-079"}
    group_ids = set(comparison["acceptance"]["group_violation_exception_ids"])
    checks.append({
        "id": "group_plan_hazard_detected",
        "name": "负面对照：整组纠正回放确实误覆盖至少 4 条有效例外（校验有牙齿）",
        "passed": comparison["acceptance"]["group_violations_detected"] and expected_group_ids.issubset(group_ids),
        "detail": f"整组策略命中例外 {sorted(group_ids)}，共 {g_rep['stats']['violation_count']} 处保护键改写",
    })
    tt_passed = all(t["passed"] for t in time_travel)
    checks.append({
        "id": "time_travel_expiry",
        "name": "时间推进到例外到期后，db-01 判定翻转为到期未纠正",
        "passed": tt_passed,
        "detail": "2026-12-05T13:00Z 重跑：" + ("db-01 产生 DRIFT_EXCEPTION_EXPIRED 的 set 动作" if tt_passed else "翻转不符合预期"),
    })
    checks.append({
        "id": "evidence_loop_catches_hidden_drift",
        "name": "补采闭环抓到缺失键背后的旧漂移（cache-01 agent.version 2.3.0）并修复",
        "passed": any(
            f["host_id"] == "cache-01" and f["key"] == "agent.version" and f["after"] == "2.4.1"
            for f in e_inv["wave2_newly_confirmed_fixes"]
        ),
        "detail": "第二波修复记录：" + ", ".join(
            f"{f['host_id']}.{f['key']} {f['before']}→{f['after']}"
            for f in e_inv["wave2_newly_confirmed_fixes"]
        ) or "无第二波修复",
    })

    result = {
        "tool": "config-reconcile-demo",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data_dir": str(data_dir.resolve()),
        "out_dir": str(out_dir.resolve()),
        "seed": bundle["seed"],
        "as_of": bundle["as_of_str"],
        "batch_collected_at": bundle["batch_collected_at"],
        "target_effective": bundle["target"],
        "applied_revisions": bundle["applied_revisions"],
        "revisions": bundle["revisions"],
        "stats": bundle["stats"],
        "decisions": decisions,
        "expectation_checks": expectation_checks,
        "time_travel": time_travel,
        "checks": checks,
        "plans": {"group": group_plan, "evidence": evidence_plan},
        "comparison": comparison,
        "all_checks_passed": all(c["passed"] for c in checks),
    }

    paths = write_outputs(result, out_dir)
    result["artifact_paths"] = paths
    return result
