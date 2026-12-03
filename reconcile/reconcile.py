"""对账引擎。

输入三类证据（由 pipeline 组装为 bundle）：
- target_state：键目录 + 目标修订历史（按 effective_at 折叠出 AS_OF 时刻目标）
- samples：每主机当前采样（ok / partial / failed），可带 prior_sample
- exceptions：带 [valid_from, expires_at) 窗口与 granted 授权值的临时例外

判定原则：
1. 采集缺失 = 证据未知（unknown），绝不等于“配置已恢复/合规”；
   历史采样只能作为线索（last_known_drift），触发补采动作。
2. 值一致 → compliant，即使存在例外记录也不产生动作。
3. 值不一致且存在“当前有效”的覆盖例外：
   - 实测值落在 granted 授权值内（或例外为键级覆盖）→ authorized_drift，不动；
   - 实测值与 granted 冲突 → exception_grant_mismatch，转人工复核，禁止自动写。
4. 无有效例外覆盖（无记录 / 已到期 / 尚未生效）→ drift_unauthorized，生成 set_config。
5. 到期例外不提供任何保护；未生效例外同样不保护当前偏离。
"""
from __future__ import annotations

from typing import Any

from .model import parse_ts, values_equal, slug

WATCH_WINDOW_HOURS = 48.0

# 判定状态 / 原因码
COMPLIANT = "compliant"
DRIFT_UNAUTHORIZED = "drift_unauthorized"
AUTHORIZED_DRIFT = "authorized_drift"
EXCEPTION_GRANT_MISMATCH = "exception_grant_mismatch"
UNKNOWN = "unknown"

REASON_MATCH = "MATCH_TARGET"
REASON_NO_EXCEPTION = "DRIFT_NO_EXCEPTION"
REASON_EXPIRED = "DRIFT_EXCEPTION_EXPIRED"
REASON_NOT_YET_ACTIVE = "DRIFT_EXCEPTION_NOT_YET_ACTIVE"
REASON_AUTHORIZED = "AUTHORIZED_EXCEPTION"
REASON_GRANT_MISMATCH = "EXCEPTION_GRANT_MISMATCH"
REASON_KEY_MISSING = "EVIDENCE_MISSING_KEY"
REASON_HOST_FAILED = "COLLECTION_FAILED"


def fold_target(revisions: list[dict[str, Any]], as_of: Any) -> tuple[dict[str, Any], list[str]]:
    """按生效时间顺序折叠修订，返回 AS_OF 时刻的目标值与已应用修订 ID。"""
    as_of_dt = parse_ts(as_of)
    target: dict[str, Any] = {}
    applied: list[str] = []
    for rev in sorted(revisions or [], key=lambda r: parse_ts(r["effective_at"])):
        if parse_ts(rev["effective_at"]) <= as_of_dt:
            target.update(rev.get("changes", {}))
            applied.append(rev["revision_id"])
    return target, applied


def exception_window_state(exc: dict[str, Any], as_of: Any) -> str:
    """返回例外在 as_of 时刻的窗口状态：active / pending / expired。"""
    as_of_dt = parse_ts(as_of)
    valid_from = parse_ts(exc["valid_from"])
    expires_at = parse_ts(exc["expires_at"])
    if as_of_dt < valid_from:
        return "pending"
    if as_of_dt >= expires_at:
        return "expired"
    return "active"


def covering_exceptions(exceptions: list[dict[str, Any]], host_id: str, key: str) -> list[dict[str, Any]]:
    return [
        e for e in exceptions
        if e.get("host_id") == host_id and key in e.get("keys", [])
    ]


def _exception_brief(exc: dict[str, Any]) -> dict[str, Any]:
    return {
        "exception_id": exc["exception_id"],
        "reason": exc.get("reason"),
        "owner": exc.get("owner"),
        "valid_from": exc["valid_from"],
        "expires_at": exc["expires_at"],
        "granted": exc.get("granted", {}),
    }


def _revision_for_key(revisions: list[dict[str, Any]], key: str, as_of: Any) -> dict[str, Any] | None:
    """找到 as_of 时刻最后一个改动该键的已生效修订。"""
    as_of_dt = parse_ts(as_of)
    last = None
    for rev in sorted(revisions or [], key=lambda r: parse_ts(r["effective_at"])):
        if parse_ts(rev["effective_at"]) <= as_of_dt and key in rev.get("changes", {}):
            last = rev
    return last


def _make_action(action_type: str, host_id: str, key: str | None, reason_code: str,
                 *, target: Any = None, observed: Any = None,
                 exception_id: str | None = None, keys: list[str] | None = None,
                 evidence: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if action_type == "set_config":
        action_id = f"act-{host_id}-set-{slug(key)}"
    elif action_type == "recollect":
        scope = "host" if key is None else slug(key)
        action_id = f"act-{host_id}-recollect-{scope}"
    else:  # review_exception
        action_id = f"act-{host_id}-review-{slug(key) or 'host'}"
    return {
        "action_id": action_id,
        "type": action_type,
        "host_id": host_id,
        "key": key,
        "keys": keys or ([key] if key is not None else []),
        "target": target,
        "observed": observed,
        "reason_code": reason_code,
        "exception_id": exception_id,
        "evidence": evidence or [],
    }


def evaluate_key(*, host_id: str, key_meta: dict[str, Any], target_value: Any,
                 sample: dict[str, Any], exceptions: list[dict[str, Any]],
                 revisions: list[dict[str, Any]], as_of: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """评估单个主机 × 单个配置键，返回 (键结果, 该键产生的动作)。"""
    key = key_meta["key"]
    rev = _revision_for_key(revisions, key, as_of)
    basis_target: dict[str, Any] = {
        "kind": "target",
        "key": key,
        "target_value": target_value,
        "revision_id": rev["revision_id"] if rev else None,
        "revision_effective_at": rev["effective_at"] if rev else None,
        "revision_title": rev.get("title") if rev else None,
    }

    key_result: dict[str, Any] = {
        "key": key,
        "description": key_meta.get("description"),
        "type": key_meta.get("type"),
        "target": target_value,
        "presence": "present",
        "observed": None,
        "state": COMPLIANT,
        "reason_code": REASON_MATCH,
        "exception": None,
        "last_observed": None,
        "last_observed_at": None,
        "last_known_drift": False,
        "basis": [basis_target],
    }
    actions: list[dict[str, Any]] = []

    config = sample.get("config", {}) or {}
    present = key in config

    # ---------- 证据缺失：未知，不能判恢复 ----------
    if not present:
        is_host_failure = sample.get("status") == "failed"
        key_result["presence"] = "missing"
        key_result["state"] = UNKNOWN
        key_result["reason_code"] = REASON_HOST_FAILED if is_host_failure else REASON_KEY_MISSING
        key_result["basis"].append({
            "kind": "collection_gap",
            "sample_status": sample.get("status"),
            "collected_at": sample.get("collected_at"),
            "missing_keys": sample.get("missing_keys", []),
            "errors": sample.get("collection_errors", []),
        })
        prior = sample.get("prior_sample") or {}
        prior_config = prior.get("config", {}) or {}
        if key in prior_config:
            last_obs = prior_config[key]
            key_result["last_observed"] = last_obs
            key_result["last_observed_at"] = prior.get("collected_at")
            key_result["last_known_drift"] = not values_equal(last_obs, target_value)
            key_result["basis"].append({
                "kind": "prior_sample",
                "collected_at": prior.get("collected_at"),
                "observed": last_obs,
                "last_known_drift": key_result["last_known_drift"],
                "note": "当前采集缺失；历史采样仅为线索，不能据此认定配置已恢复",
            })
        actions.append(_make_action(
            "recollect", host_id, key, key_result["reason_code"],
            keys=[key],
            evidence=[b for b in key_result["basis"] if b["kind"] in ("collection_gap", "prior_sample")],
        ))
        return key_result, actions

    # ---------- 证据存在：比较 ----------
    observed = config[key]
    key_result["observed"] = observed
    key_result["basis"].append({
        "kind": "sample",
        "collected_at": sample.get("collected_at"),
        "sample_status": sample.get("status"),
        "observed": observed,
    })

    if values_equal(observed, target_value):
        key_result["state"] = COMPLIANT
        key_result["reason_code"] = REASON_MATCH
        return key_result, actions

    # 偏离：检查例外覆盖（按时间窗区分 active / expired / pending）
    covers = covering_exceptions(exceptions, host_id, key)
    active = [e for e in covers if exception_window_state(e, as_of) == "active"]

    if active:
        authorized_exc = None
        conflict_exc = None
        for exc in active:
            granted = exc.get("granted", {}) or {}
            if key not in granted:
                # 键级覆盖：例外授权该键在窗口内偏离目标
                authorized_exc = exc
                break
            if values_equal(observed, granted[key]):
                authorized_exc = exc
                break
            if conflict_exc is None:
                conflict_exc = exc

        if authorized_exc is not None:
            key_result["state"] = AUTHORIZED_DRIFT
            key_result["reason_code"] = REASON_AUTHORIZED
            key_result["exception"] = _exception_brief(authorized_exc)
            key_result["basis"].append({
                "kind": "exception",
                "exception_id": authorized_exc["exception_id"],
                "window": [authorized_exc["valid_from"], authorized_exc["expires_at"]],
                "granted": authorized_exc.get("granted", {}),
                "matches_granted": key in (authorized_exc.get("granted") or {}) and
                    values_equal(observed, (authorized_exc.get("granted") or {}).get(key)),
                "note": "偏离发生在有效维护例外窗口内且与授权状态一致，本次不纠正",
            })
            return key_result, actions

        # 有效例外覆盖该键，但实测值连授权值都不符 → 冲突，人工复核
        exc = conflict_exc or active[0]
        key_result["state"] = EXCEPTION_GRANT_MISMATCH
        key_result["reason_code"] = REASON_GRANT_MISMATCH
        key_result["exception"] = _exception_brief(exc)
        key_result["basis"].append({
            "kind": "exception_conflict",
            "exception_id": exc["exception_id"],
            "window": [exc["valid_from"], exc["expires_at"]],
            "granted": exc.get("granted", {}),
            "observed": observed,
            "note": "有效例外的授权值与实测不一致；例外不能为该实际值背书，需人工复核，自动计划不得写入该键",
        })
        actions.append(_make_action(
            "review_exception", host_id, key, REASON_GRANT_MISMATCH,
            observed=observed, exception_id=exc["exception_id"],
            evidence=[b for b in key_result["basis"] if b["kind"] in ("sample", "exception_conflict")],
        ))
        return key_result, actions

    # 无有效例外：判定未授权偏离，按例外记录的时间状态给出原因
    expired = [e for e in covers if exception_window_state(e, as_of) == "expired"]
    pending = [e for e in covers if exception_window_state(e, as_of) == "pending"]
    if expired:
        exc = expired[0]
        reason = REASON_EXPIRED
    elif pending:
        exc = pending[0]
        reason = REASON_NOT_YET_ACTIVE
    else:
        exc = None
        reason = REASON_NO_EXCEPTION

    key_result["state"] = DRIFT_UNAUTHORIZED
    key_result["reason_code"] = reason
    if exc is not None:
        key_result["exception"] = _exception_brief(exc)
        key_result["basis"].append({
            "kind": "exception_record",
            "exception_id": exc["exception_id"],
            "window": [exc["valid_from"], exc["expires_at"]],
            "window_state": exception_window_state(exc, as_of),
            "granted": exc.get("granted", {}),
            "note": ("例外已到期，不再覆盖当前偏离" if reason == REASON_EXPIRED
                     else "例外尚未生效，当前偏离不受保护"),
        })
    actions.append(_make_action(
        "set_config", host_id, key, reason,
        target=target_value, observed=observed,
        exception_id=(exc["exception_id"] if exc else None),
        evidence=[b for b in key_result["basis"] if b["kind"] in ("target", "sample", "exception_record")],
    ))
    return key_result, actions


def _classify(host_sample_status: str, key_results: list[dict[str, Any]]) -> str:
    states = {kr["state"] for kr in key_results}
    reasons = {kr["reason_code"] for kr in key_results}
    if EXCEPTION_GRANT_MISMATCH in states:
        return "exception_conflict"
    if host_sample_status == "failed" and UNKNOWN in states and DRIFT_UNAUTHORIZED not in states:
        return "collection_failed"
    if UNKNOWN in states and DRIFT_UNAUTHORIZED in states:
        return "partial_collection_with_drift"
    if UNKNOWN in states:
        return "collection_gap"
    if DRIFT_UNAUTHORIZED in states:
        if REASON_EXPIRED in reasons:
            return "expired_exception_drift"
        if REASON_NOT_YET_ACTIVE in reasons:
            return "pending_exception_drift"
        return "drift_unauthorized"
    if AUTHORIZED_DRIFT in states:
        return "authorized_exception"
    return "compliant"


CLASSIFICATION_LABELS = {
    "compliant": "合规",
    "drift_unauthorized": "未授权偏离",
    "authorized_exception": "有效例外保护中",
    "exception_conflict": "例外授权值冲突",
    "collection_gap": "采集缺失待补采",
    "collection_failed": "整主机采集失败",
    "partial_collection_with_drift": "局部采集缺失且有确认偏离",
    "expired_exception_drift": "例外到期仍漂移",
    "pending_exception_drift": "例外未生效即漂移",
}

ACTION_LABELS = {
    "set_config": "下发目标配置",
    "recollect": "重新采集",
    "review_exception": "人工复核例外冲突",
    "watch_exception": "例外到期跟踪",
}


def reconcile_host(host: dict[str, Any], sample: dict[str, Any], bundle: dict[str, Any],
                   as_of: Any = None) -> dict[str, Any]:
    """对单台主机执行完整对账，返回结构化决策。"""
    as_of_dt = parse_ts(as_of or bundle["as_of_dt"])
    as_of_str = as_of.strftime("%Y-%m-%dT%H:%M:%SZ") if hasattr(as_of, "strftime") else str(as_of or bundle["as_of_str"])
    host_id = host["host_id"]

    key_results: list[dict[str, Any]] = []
    raw_actions: list[dict[str, Any]] = []
    for key_meta in bundle["key_catalog"]:
        kr, key_actions = evaluate_key(
            host_id=host_id,
            key_meta=key_meta,
            target_value=bundle["target"][key_meta["key"]],
            sample=sample,
            exceptions=bundle["exceptions"],
            revisions=bundle["revisions"],
            as_of=as_of_dt,
        )
        key_results.append(kr)
        raw_actions.extend(key_actions)

    # 补采动作按主机聚合：一台主机最多一条 recollect，覆盖该主机全部未知键。
    actions = [a for a in raw_actions if a["type"] != "recollect"]
    unknown_key_results = [kr for kr in key_results if kr["state"] == UNKNOWN]
    if unknown_key_results:
        unknown_keys = [kr["key"] for kr in unknown_key_results]
        host_failed = sample.get("status") == "failed"
        recollect_evidence: list[dict[str, Any]] = []
        for kr in unknown_key_results:
            for b in kr["basis"]:
                if b.get("kind") in ("collection_gap", "prior_sample") and b not in recollect_evidence:
                    recollect_evidence.append(b)
        actions.append(_make_action(
            "recollect", host_id, None,
            REASON_HOST_FAILED if host_failed else REASON_KEY_MISSING,
            keys=unknown_keys,
            evidence=recollect_evidence,
        ))

    # 到期临近的有效例外 → 咨询项（不是当前纠正动作）
    advisories: list[dict[str, Any]] = []
    for exc in bundle["exceptions"]:
        if exc.get("host_id") != host_id:
            continue
        if exception_window_state(exc, as_of_dt) != "active":
            continue
        hours = (parse_ts(exc["expires_at"]) - as_of_dt).total_seconds() / 3600.0
        if hours <= WATCH_WINDOW_HOURS:
            advisories.append({
                "type": "watch_exception",
                "exception_id": exc["exception_id"],
                "keys": exc.get("keys", []),
                "expires_at": exc["expires_at"],
                "hours_remaining": round(hours, 1),
                "message": f"例外 {exc['exception_id']} 将于 {exc['expires_at']} 到期（约 {hours:.1f} 小时后），到期后覆盖的偏离将转为待纠正",
            })

    classification = _classify(sample.get("status", "ok"), key_results)
    corrective = [a for a in actions if a["type"] in ("set_config", "recollect", "review_exception")]
    needs_action = bool(corrective)

    evidence_refs: list[str] = [
        f"sample:{host_id}:{sample.get('collected_at')}",
    ]
    for rev_id in bundle.get("applied_revisions", []):
        evidence_refs.append(f"target-revision:{rev_id}")
    for exc in bundle["exceptions"]:
        if exc.get("host_id") == host_id:
            evidence_refs.append(
                f"exception:{exc['exception_id']}:{exception_window_state(exc, as_of_dt)}"
            )

    return {
        "host_id": host_id,
        "role": host.get("role"),
        "hostname": host.get("hostname"),
        "ip": host.get("ip"),
        "zone": host.get("zone"),
        "owner": host.get("owner"),
        "env": host.get("env"),
        "as_of": as_of_str,
        "sample": {
            "status": sample.get("status"),
            "collected_at": sample.get("collected_at"),
            "collector": sample.get("collector"),
            "missing_keys": sample.get("missing_keys", []),
            "error_count": len(sample.get("collection_errors", []) or []),
            "has_prior_sample": bool(sample.get("prior_sample")),
        },
        "classification": classification,
        "classification_label": CLASSIFICATION_LABELS[classification],
        "needs_action": needs_action,
        "corrective_actions": actions,
        "advisories": advisories,
        "key_results": key_results,
        "evidence_refs": evidence_refs,
    }


def reconcile_bundle(bundle: dict[str, Any], as_of: Any = None) -> list[dict[str, Any]]:
    """对 bundle 中全部主机执行对账，并把统计写回 bundle。"""
    as_of_dt = parse_ts(as_of or bundle["as_of_dt"])
    bundle["as_of_dt"] = as_of_dt
    bundle["as_of_str"] = as_of_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    bundle["target"], bundle["applied_revisions"] = fold_target(bundle["revisions"], as_of_dt)

    decisions: list[dict[str, Any]] = []
    for host in bundle["inventory"]:
        sample = bundle["samples_by_id"][host["host_id"]]
        decisions.append(reconcile_host(host, sample, bundle, as_of_dt))
    bundle["decisions"] = decisions
    bundle["stats"] = build_stats(decisions, bundle)
    return decisions


def build_stats(decisions: list[dict[str, Any]], bundle: dict[str, Any]) -> dict[str, Any]:
    by_classification: dict[str, int] = {}
    action_counts: dict[str, int] = {}
    key_states: dict[str, int] = {}
    for d in decisions:
        by_classification[d["classification"]] = by_classification.get(d["classification"], 0) + 1
        for a in d["corrective_actions"]:
            action_counts[a["type"]] = action_counts.get(a["type"], 0) + 1
        for adv in d["advisories"]:
            action_counts[adv["type"]] = action_counts.get(adv["type"], 0) + 1
        for kr in d["key_results"]:
            key_states[kr["state"]] = key_states.get(kr["state"], 0) + 1

    active_exceptions = [
        e["exception_id"] for e in bundle["exceptions"]
        if exception_window_state(e, bundle["as_of_dt"]) == "active"
    ]
    return {
        "hosts_total": len(decisions),
        "hosts_needing_action": sum(1 for d in decisions if d["needs_action"]),
        "hosts_no_action": sum(1 for d in decisions if not d["needs_action"]),
        "by_classification": by_classification,
        "action_counts": action_counts,
        "key_state_counts": key_states,
        "keys_evaluated": sum(len(d["key_results"]) for d in decisions),
        "active_exception_ids": active_exceptions,
        "active_exception_count": len(active_exceptions),
    }


def reconcile_at(bundle: dict[str, Any], at: str) -> list[dict[str, Any]]:
    """以另一个基准时间重新对账（用于例外到期时间推进验证），返回精简决策。"""
    target, applied = fold_target(bundle["revisions"], at)
    ctx = dict(bundle)
    ctx["target"] = target
    ctx["applied_revisions"] = applied
    ctx["as_of_dt"] = parse_ts(at)
    ctx["as_of_str"] = at
    out = []
    for host in bundle["inventory"]:
        sample = bundle["samples_by_id"][host["host_id"]]
        d = reconcile_host(host, sample, ctx, parse_ts(at))
        out.append({
            "host_id": d["host_id"],
            "classification": d["classification"],
            "classification_label": d["classification_label"],
            "needs_action": d["needs_action"],
            "actions": [
                {"type": a["type"], "key": a.get("key"), "reason_code": a["reason_code"],
                 "exception_id": a.get("exception_id")}
                for a in d["corrective_actions"]
            ],
        })
    return out
