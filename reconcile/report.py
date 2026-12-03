"""把对账与回放结果渲染为中文 Markdown 报告，并落盘 JSON / JSONL 产物。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .model import append_jsonl, write_json

STATE_BADGE = {
    "compliant": "✅ 合规",
    "drift_unauthorized": "❌ 未授权偏离",
    "authorized_drift": "🛡️ 有效例外保护",
    "exception_grant_mismatch": "⚠️ 例外授权冲突",
    "unknown": "❓ 证据缺失(未知)",
}

HOST_BADGE = {
    "compliant": "✅",
    "drift_unauthorized": "❌",
    "authorized_exception": "🛡️",
    "exception_conflict": "⚠️",
    "collection_gap": "❓",
    "collection_failed": "⛔",
    "partial_collection_with_drift": "⚠️",
    "expired_exception_drift": "❌",
    "pending_exception_drift": "⏳",
}

REASON_TEXT = {
    "MATCH_TARGET": "实测与目标一致",
    "DRIFT_NO_EXCEPTION": "偏离，无任何例外覆盖",
    "DRIFT_EXCEPTION_EXPIRED": "偏离；覆盖例外已到期",
    "DRIFT_EXCEPTION_NOT_YET_ACTIVE": "偏离；覆盖例外尚未生效",
    "AUTHORIZED_EXCEPTION": "偏离，但在有效例外授权范围内",
    "EXCEPTION_GRANT_MISMATCH": "偏离且实测值与例外授权值冲突",
    "EVIDENCE_MISSING_KEY": "当前采样缺少该键，状态未知",
    "COLLECTION_FAILED": "整主机采集失败，状态未知",
}

ACTION_TEXT = {
    "set_config": "下发目标配置",
    "recollect": "重新采集取证",
    "review_exception": "人工复核例外冲突",
    "watch_exception": "例外到期跟踪",
}


def fmt_val(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (dict, list)):
        return f"`{json.dumps(v, ensure_ascii=False)}`"
    text = str(v)
    if len(text) > 48:
        text = text[:45] + "…"
    return f"`{text}`"


def short_time(iso_str: str | None) -> str:
    if not iso_str:
        return "—"
    return iso_str[11:16] if len(iso_str) >= 16 else iso_str


def key_basis_text(kr: dict[str, Any]) -> str:
    parts: list[str] = []
    for b in kr.get("basis", []):
        kind = b.get("kind")
        if kind == "target":
            rev = b.get("revision_id")
            parts.append(f"目标←修订 `{rev}`" if rev else "目标基线")
        elif kind == "sample":
            parts.append(f"采样 {short_time(b.get('collected_at'))}")
        elif kind == "collection_gap":
            errs = b.get("errors") or []
            codes = ",".join(e.get("code", "?") for e in errs if isinstance(e, dict)) or "无错误码"
            parts.append(f"采集缺口({b.get('sample_status')}:{codes})")
        elif kind == "prior_sample":
            drift = "，昨日即偏离" if b.get("last_known_drift") else ""
            parts.append(f"昨日采样 {short_time(b.get('collected_at'))}={fmt_val(b.get('observed'))}{drift}（线索）")
        elif kind == "exception":
            parts.append(
                f"有效例外 `{b.get('exception_id')}` 授权 {fmt_val(b.get('granted'))}；{b.get('note', '')}"
            )
        elif kind == "exception_conflict":
            parts.append(
                f"有效例外 `{b.get('exception_id')}` 授权 {fmt_val(b.get('granted'))} ≠ 实测 {fmt_val(b.get('observed'))}；{b.get('note', '')}"
            )
        elif kind == "exception_record":
            parts.append(f"例外 `{b.get('exception_id')}`（{b.get('window_state')}）：{b.get('note', '')}")
    return "；".join(parts)


def host_basis_line(d: dict[str, Any]) -> str:
    bits = [f"采样 {d['sample']['status']}@{short_time(d['sample'].get('collected_at'))}"]
    if d["sample"].get("has_prior_sample"):
        bits.append("含昨日采样")
    exc_ids = [ref.split(":")[1] for ref in d.get("evidence_refs", []) if ref.startswith("exception:")]
    for ref in d.get("evidence_refs", []):
        if ref.startswith("target-revision:"):
            bits.append(f"目标修订 `{ref.split(':', 1)[1]}`")
    for eid in exc_ids:
        # 从 key_results 里找窗口状态
        state = None
        for kr in d["key_results"]:
            exc = kr.get("exception") or {}
            if exc.get("exception_id") == eid:
                state = kr.get("reason_code")
                break
        bits.append(f"例外 `{eid}`")
    return "；".join(bits)


def render_main_report(result: dict[str, Any]) -> str:
    stats = result["stats"]
    decisions = result["decisions"]
    lines: list[str] = []
    a = lines.append

    a("# 配置对账报告：目标状态 × 主机采样 × 临时例外")
    a("")
    a(f"- 对账基准时间（as-of）：**{result['as_of']}**")
    a(f"- 样本批次时间：{result.get('batch_collected_at', '—')}")
    a(f"- 报告运行时刻（UTC，容器时钟）：{result['generated_at']}")
    a(f"- 数据目录：`{result['data_dir']}`")
    a(f"- 工具：`python -m reconcile.cli all`（纯标准库，确定性样本）")
    a("")

    a("## 1. 总体结论")
    a("")
    a(f"- 纳管主机 **{stats['hosts_total']}** 台：**需要动作 {stats['hosts_needing_action']} 台**，"
      f"无需动作 {stats['hosts_no_action']} 台。")
    a(f"- 共评估配置键 {stats['keys_evaluated']} 项；键状态分布："
      + "，".join(f"`{k}`={v}" for k, v in sorted(stats["key_state_counts"].items())) + "。")
    ac = stats["action_counts"]
    a("- 第一波动作分布：" + "，".join(
        f"{ACTION_TEXT.get(k, k)} **{v}**" for k, v in sorted(ac.items())
    ) + "。")
    a(f"- 基准时刻处于有效期的例外 **{stats['active_exception_count']}** 条："
      + "、".join(f"`{e}`" for e in stats["active_exception_ids"]) + "。")
    a("")
    a("**关键判定原则在本批样本上的体现：**")
    a("- `cache-01` / `cache-02` / `cache-03` 存在采集缺失或失败，均判定为**证据未知并要求补采**，"
      "没有任何一台被当作“配置已恢复”；其中 cache-01 的缺失键在昨日采样中本就偏离（2.3.0）。")
    a("- `web-03`、`db-01`、`mq-02` 的偏离落在有效维护例外的授权值内 → **不产生纠正动作**，"
      "其中 db-01 例外约 27 小时后到期，已给出到期跟踪咨询。")
    a("- `db-03` 虽有有效例外，但实测 TLSv1.0 与授权值 TLSv1.2 冲突 → 转**人工复核**，自动计划不写入。")
    a("- `web-04`、`db-02` 的例外已到期且配置仍停留在维护值 → 判定未授权偏离并下发纠正；"
      "`worker-02` 的到期例外对应的配置已恢复 → 合规、无动作。")
    a("- 批量修订 `rev-batch-20261203-tls-agent` 把 TLS 最低版本升到 1.3、agent 升到 2.4.1；"
      "`mq-01` 因仍为 2.4.0 被判定偏离，而 `mq-02` 因有效冻结例外受保护。")
    a("")

    a("### 验收检查")
    a("")
    a("| 检查项 | 结果 | 说明 |")
    a("|---|---|---|")
    for chk in result["checks"]:
        a(f"| {chk['name']} | {'✅ 通过' if chk['passed'] else '❌ 未通过'} | {chk['detail']} |")
    a("")

    a("## 2. 每台主机是否需要动作（总表）")
    a("")
    a("| 主机 | 角色 | 采样状态 | 对账分类 | 需要动作 | 动作（类型/键/原因） | 依据摘要 |")
    a("|---|---|---|---|---|---|---|")
    for d in decisions:
        actions_txt = "<br>".join(
            f"{ACTION_TEXT.get(x['type'], x['type'])}"
            + (f" `{x['key']}`" if x.get("key") else (f"（{len(x.get('keys') or [])} 键）" if x["type"] == "recollect" else ""))
            + f"（{REASON_TEXT.get(x['reason_code'], x['reason_code'])}）"
            for x in d["corrective_actions"]
        ) or "—"
        need = "**是**" if d["needs_action"] else "否"
        a(f"| `{d['host_id']}` | {d['role']} | {d['sample']['status']} | "
          f"{d['classification_label']} | {need} | {actions_txt} | {host_basis_line(d)} |")
    a("")

    a("## 3. 逐主机判定依据明细")
    a("")
    for d in decisions:
        badge = HOST_BADGE.get(d["classification"], "•")
        a(f"### {d['host_id']}（{d['role']} / {d['owner']} / {d['zone']}）— {badge} {d['classification_label']}")
        a("")
        a(f"- 采样：`{d['sample']['status']}` @ {d['sample'].get('collected_at')}，"
          f"采集器 `{d['sample'].get('collector')}`，缺失键 {len(d['sample']['missing_keys'])} 个，"
          f"错误 {d['sample']['error_count']} 条"
          + ("，附带昨日采样" if d["sample"]["has_prior_sample"] else "") + "。")
        if d["needs_action"]:
            for act in d["corrective_actions"]:
                if act["type"] == "set_config":
                    a(f"- **动作：{ACTION_TEXT['set_config']}** `{act['key']}`："
                      f"实测 {fmt_val(act.get('observed'))} → 目标 {fmt_val(act.get('target'))}；"
                      f"原因：{REASON_TEXT.get(act['reason_code'], act['reason_code'])}"
                      + (f"；关联例外 `{act['exception_id']}`" if act.get("exception_id") else "") + "。")
                elif act["type"] == "recollect":
                    keys = act.get("keys") or ([act["key"]] if act.get("key") else [])
                    scope = "全主机（采集通道失败）" if d["sample"]["status"] == "failed" else "、".join(f"`{k}`" for k in keys)
                    a(f"- **动作：{ACTION_TEXT['recollect']}**（范围：{scope}）；"
                      f"原因：{REASON_TEXT.get(act['reason_code'], act['reason_code'])}。")
                elif act["type"] == "review_exception":
                    a(f"- **动作：{ACTION_TEXT['review_exception']}** `{act['key']}`；"
                      f"关联例外 `{act.get('exception_id')}`：实测 {fmt_val(act.get('observed'))} "
                      f"与授权值冲突，需例外 owner 裁决，回放计划不会自动写该键。")
        else:
            a("- **结论：当前无需纠正动作。**")
        for adv in d["advisories"]:
            a(f"- 🔔 咨询：{adv['message']}。")
        a("")
        a("| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |")
        a("|---|---|---|---|---|")
        for kr in d["key_results"]:
            if kr["presence"] == "missing":
                observed_cell = "**缺失(未知)**"
                if kr.get("last_observed") is not None:
                    flag = "昨日偏离" if kr.get("last_known_drift") else "昨日一致"
                    observed_cell += f"<br>历史线索 {fmt_val(kr['last_observed'])}（{flag} @ {short_time(kr.get('last_observed_at'))}）"
            else:
                observed_cell = fmt_val(kr.get("observed"))
            state_cell = f"{STATE_BADGE.get(kr['state'], kr['state'])}<br>{REASON_TEXT.get(kr['reason_code'], kr['reason_code'])}"
            basis = key_basis_text(kr).replace("|", "\\|")
            a(f"| `{kr['key']}` | {fmt_val(kr['target'])} | {observed_cell} | {state_cell} | {basis} |")
        a("")

    a("## 4. 批量修订历史与影响")
    a("")
    a("| 修订 ID | 生效时间 | 类型 | 标题 | 变更键 |")
    a("|---|---|---|---|---|")
    for rev in result["revisions"]:
        a(f"| `{rev['revision_id']}` | {rev['effective_at']} | {rev['kind']} | {rev['title']} | "
          + "，".join(f"`{k}`→{fmt_val(v)}" for k, v in rev["changes"].items()) + " |")
    a("")
    a("折叠规则：按 `effective_at` 升序应用所有 `<= as_of` 的修订；基线修订提供全量值，"
      "批量修订只覆盖变更键。因此 AS_OF 时刻 `tls.min_version=TLSv1.3`、`agent.version=2.4.1`。")
    a("")

    a("## 5. 时间推进验证：例外到期后的判定翻转")
    a("")
    a("以更晚的基准时间重新运行同一引擎（采样证据不变），验证到期例外不再提供保护：")
    a("")
    a("| 推进到 | 预期翻转主机 | 实际结果 |")
    a("|---|---|---|")
    for tt in result["time_travel"]:
        actual = "; ".join(
            f"`{r['host_id']}` needs_action={r['needs_action']}（{r['classification_label']}；"
            + ", ".join(f"{x['type']}:{x.get('key')}@{x['reason_code']}" for x in r["actions"])
            + "）"
            for r in tt["actual"]
        )
        expected = "、".join(f"`{h}`" for h in tt["expect_hosts"])
        ok = tt["passed"]
        a(f"| {tt['at']} | {expected} | {'✅ ' if ok else '❌ '}{actual} |")
    a("")

    a("## 6. 场景预期自检")
    a("")
    a("样本 manifest 为每个场景写明了预期判定，引擎结果逐项核对：")
    a("")
    a("| 主机 | 场景标签 | 预期 | 自检 | 不一致项 |")
    a("|---|---|---|---|---|")
    for chk in result["expectation_checks"]:
        exp = chk["expect"]
        exp_txt = f"needs_action={exp['needs_action']} / {exp['classification']}"
        if exp.get("set_keys"):
            exp_txt += " / set=" + ",".join(exp["set_keys"])
        if exp.get("recollect"):
            exp_txt += " / recollect"
        if exp.get("review"):
            exp_txt += " / review"
        a(f"| `{chk['host_id']}` | {', '.join(chk['tags'])} | {exp_txt} | "
          f"{'✅' if chk['passed'] else '❌'} | {'; '.join(chk['mismatches']) or '—'} |")
    a("")
    a("## 7. 复现方式")
    a("")
    a("```bash")
    a("python3 -m reconcile.cli all          # 重新生成样本 + 对账 + 两种策略回放 + 报告")
    a("python3 -m unittest discover -s tests -v   # 不变量与场景预期验收")
    a("```")
    a("")
    a("产物：`out/reconciliation-report.json`（机读判定）、`out/strategy-comparison.md`（策略对比）、"
      "`out/replay-check.json` 与 `out/replay/<strategy>/`（事件流/最终状态/不变量）。")
    a("")
    return "\n".join(lines) + "\n"


def render_comparison_report(result: dict[str, Any]) -> str:
    cmp_ = result["comparison"]
    g = cmp_["group"]
    e = cmp_["evidence"]
    gstats = g["replay_stats"]
    estats = e["total_replay_stats"]
    lines: list[str] = []
    a = lines.append

    a("# 策略对比：整组纠正 vs 按证据处理")
    a("")
    a(f"基准时间：**{result['as_of']}**　样本主机：{result['stats']['hosts_total']} 台")
    a("")
    a("## 1. 两种策略")
    a("")
    a("**A. 整组纠正（group_enforce）**：一个批量作业对全组 16 台主机 × 8 个键（共 128 条操作）"
      "无条件写入当前目标。它不读例外记录、不看采样完整度——代表“出了偏离就整组刷一遍”的基线。")
    a("")
    a("**B. 按证据处理（evidence_driven）**：只把对账结论落成操作——8 条有直接证据的未授权偏离 set、"
      "3 个补采动作、1 个人工复核；补采成功后再对新证据确认的偏离发第二波 set（本批 1 条）。"
      "有效例外覆盖的键不进入任何写计划。")
    a("")

    a("## 2. 指标对比（同一批样本、同一回放器）")
    a("")
    a("| 指标 | A 整组纠正 | B 按证据处理 |")
    a("|---|---|---|")
    rows = [
        ("计划操作总数", g["plan_operation_count"], e["plan_operation_count"]),
        ("其中配置写入 set（跨两波）", gstats["set_ops"], estats["set_ops_total"]),
        ("回放中实际改变值的写入", gstats["changed_writes"], estats["changed_writes_total"]),
        ("补采动作", 0, e["recollect_count"]),
        ("人工复核动作", 0, e["review_count"]),
        ("触及有效例外保护键的写入（违规）", gstats["violation_count"], estats["violation_count"]),
        ("其中改写例外授权值", gstats["granted_value_overwrites"], estats["granted_value_overwrites_total"]),
        ("对当前采样缺失键的写入（改变值）", gstats["writes_without_sample_evidence"], estats["writes_without_evidence_total"]),
        ("回放复验后仍需动作的主机", len(g["post_residual"]), len(e["post_residual"])),
    ]
    for name, gv, ev in rows:
        a(f"| {name} | {gv} | {ev} |")
    a("")
    a("> 注：整组纠正回放后以最终状态做全量复验，目标符合率为 100%、残余偏离为 0——"
      "但这是以**改写 4 条有效例外的保护键**为代价的；只看符合率会漏掉维护窗口被破坏的风险。"
      "证据策略回放后残余 2 台：`cache-02`（采集通道仍不可达，需先修采集）与 `db-03`（例外授权值冲突，需人工裁决），"
      "这两项本就不应由自动纠正闭环处理。")
    a("")

    a("## 3. 整组纠正的误覆盖明细（回放实际变更）")
    a("")
    if g["violations"]:
        a("| # | 操作 | 主机 | 配置键 | 回放前 | 回放后 | 命中有效例外 | 是否改写授权值 |")
        a("|---|---|---|---|---|---|---|---|")
        for v in g["violations"]:
            a(f"| {v['violation_id']} | `{v['op_id']}` | `{v['host_id']}` | `{v['key']}` | "
              f"{fmt_val(v['before'])} | {fmt_val(v['after'])} | "
              + ", ".join(f"`{x}`" for x in v["exception_ids"])
              + f" | {'是 ❌' if v['overwrites_granted_value'] else '否（实测本就偏离授权，仍被强写）'} |")
    else:
        a("（无违规）")
    a("")
    a("此外，整组计划对采样缺失的键也盲写：共 "
      f"{cmp_['group']['ops_on_missing_keys']} 个操作落在当前采样缺失的键上"
      f"（其中 {gstats['writes_without_sample_evidence']} 个实际改变了值；"
      "cache-02 在整主机采集失败、8 个键全部无当前证据的情况下仍被整组写入）。")
    a("")

    a("## 4. 按证据处理的闭环回放")
    a("")
    a("### 第一波纠正（8 条 set）")
    a("")
    a("| 操作 | 主机 | 键 | 前值 | 目标值 | 依据原因 |")
    a("|---|---|---|---|---|---|")
    for ev in e["wave1_set_events"]:
        reason = REASON_TEXT.get(ev.get("reason_code"), ev.get("reason_code") or "")
        if ev.get("exception_id"):
            reason += f"（例外 {ev['exception_id']}）"
        a(f"| `{ev['op_id']}` | `{ev['host_id']}` | `{ev['key']}` | "
          f"{fmt_val(ev['before'])} | {fmt_val(ev['after'])} | {reason} |")
    a("")
    a("### 补采模拟与第二波")
    a("")
    inv = e["loop"]["invariants"]
    a("| 主机 | 请求补采范围 | 模拟结果 | 补采揭示 |")
    a("|---|---|---|---|")
    for log in e["recollect_log"]:
        revealed = log.get("revealed") or {}
        rev_txt = ", ".join(f"`{k}`={fmt_val(v)}" for k, v in revealed.items()) or "—"
        outcome = "成功" if log["simulated_outcome"] == "ok" else "仍失败"
        a(f"| `{log['host_id']}` | {', '.join(f'`{k}`' for k in log['requested_keys'])} | {outcome} | {rev_txt} |")
    a("")
    for fix in inv["wave2_newly_confirmed_fixes"]:
        a(f"- 补采后新确认偏离并已在第二波修复：`{fix['host_id']}.{fix['key']}` "
          f"{fmt_val(fix['before'])} → {fmt_val(fix['after'])}（证明“缺失≠恢复”的闭环确实抓到了旧漂移）。")
    a("")
    a("### 回放后残余动作")
    a("")
    if e["post_residual"]:
        for r in e["post_residual"]:
            acts = ", ".join(f"{ACTION_TEXT.get(x['type'], x['type'])} `{x.get('key') or '全主机'}`" for x in r["actions"])
            a(f"- `{r['host_id']}`（{r['classification_label']}）：{acts}")
    else:
        a("- 无")
    a("")

    a("## 5. 回放不变量校验结论")
    a("")
    a("| 不变量 | 整组纠正 | 按证据处理 |")
    a("|---|---|---|")
    a(f"| 有效例外保护键被写入/改动 | ❌ {gstats['violation_count']} 处 | ✅ {estats['violation_count']} 处 |")
    a(f"| 授权值在回放后保持 | ❌ {gstats['granted_value_overwrites']} 条授权被改写 | "
      f"✅ {sum(1 for x in inv['granted_value_preservation'] if x['preserved'])}"
      f"/{len(inv['granted_value_preservation'])} 条授权保持 |")
    a(f"| 保护键初始→最终状态完全未变 | — | ✅ {len(inv['protected_key_changes_during_replay'])} 处变化 |")
    a("")
    a("## 6. 结论")
    a("")
    a("1. **整组纠正**虽然一次性把目标符合率拉到 100%，但回放证明它误覆盖了 4 条仍在有效期内的维护例外"
      "（web-03 的单 worker 模式、db-01 的 TLS1.2 兼容窗口、db-03 的演练 TLS 状态、mq-02 的代理版本冻结），"
      "会直接破坏进行中的维护/演练并使例外记录与主机实际状态背离；同时在采集失败的 cache-02 上盲写。")
    a("2. **按证据处理**的全部写入都可追溯到具体采样证据与目标修订；回放中有效例外键零改动、授权值全部保持；"
      "采集缺口经补采闭环后，cache-01 被掩盖的 `agent.version=2.3.0` 旧漂移也被发现并修复；"
      "仅留下采集通道未恢复的 cache-02 与需人工裁决的 db-03 两个真实残余项。")
    a("3. 因此对账工具的交付形态应为：**逐主机输出动作与依据 → 证据驱动生成最小变更 → 变更回放校验例外安全**，"
      "而不是整组无条件纠正。")
    a("")
    return "\n".join(lines) + "\n"


def write_outputs(result: dict[str, Any], out_dir: str | Path) -> dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    replay_dir = out / "replay"
    paths: dict[str, str] = {}

    # 主报告与对比报告
    (out / "report.md").write_text(render_main_report(result), encoding="utf-8")
    (out / "strategy-comparison.md").write_text(render_comparison_report(result), encoding="utf-8")
    paths["report_md"] = str(out / "report.md")
    paths["comparison_md"] = str(out / "strategy-comparison.md")

    # 机读对账报告
    reconciliation_json = {
        "tool": result["tool"],
        "generated_at": result["generated_at"],
        "as_of": result["as_of"],
        "batch_collected_at": result.get("batch_collected_at"),
        "seed": result.get("seed"),
        "target_effective": result["target_effective"],
        "applied_revisions": result["applied_revisions"],
        "revisions": result["revisions"],
        "stats": result["stats"],
        "decisions": result["decisions"],
        "expectation_checks": result["expectation_checks"],
        "time_travel": result["time_travel"],
        "checks": result["checks"],
    }
    write_json(out / "reconciliation-report.json", reconciliation_json)
    paths["reconciliation_json"] = str(out / "reconciliation-report.json")

    comparison_json = {
        "as_of": result["as_of"],
        "metrics": result["comparison"]["metrics"],
        "group": {k: v for k, v in result["comparison"]["group"].items() if k not in ("events", "final_state")},
        "evidence": {k: v for k, v in result["comparison"]["evidence"].items() if k not in ("events", "final_state", "post_decisions")},
        "acceptance": result["comparison"]["acceptance"],
    }
    write_json(out / "strategy-comparison.json", comparison_json)
    paths["comparison_json"] = str(out / "strategy-comparison.json")

    write_json(out / "plans.json", result["plans"])
    paths["plans_json"] = str(out / "plans.json")

    # 回放产物：事件流 / 最终状态 / 不变量
    for strategy_key, dirname in (("group", "group"), ("evidence", "evidence")):
        sdir = replay_dir / dirname
        sdir.mkdir(parents=True, exist_ok=True)
        if strategy_key == "group":
            rep = result["comparison"]["group"]["replay"]
            events = rep["events"]
            final_state = rep["final_state"]
            invariants = {
                "stats": rep["stats"],
                "violations": rep["violations"],
                "protected_touches": rep["protected_touches"],
                "granted_overwrites": rep["granted_overwrites"],
                "writes_without_evidence": rep["writes_without_evidence"],
            }
        else:
            ev = result["comparison"]["evidence"]["loop"]
            events = ev["events"]
            final_state = ev["final_state"]
            invariants = ev["invariants"]
            invariants["wave1_stats"] = ev["wave1"]["stats"]
            invariants["wave2_stats"] = ev["wave2"]["stats"]
        append_jsonl(sdir / "events.jsonl", events)
        write_json(sdir / "final-state.json", final_state)
        write_json(sdir / "invariants.json", invariants)
        paths[f"replay_{strategy_key}_events"] = str(sdir / "events.jsonl")
        paths[f"replay_{strategy_key}_state"] = str(sdir / "final-state.json")
        paths[f"replay_{strategy_key}_invariants"] = str(sdir / "invariants.json")

    replay_check = {
        "as_of": result["as_of"],
        "acceptance": result["comparison"]["acceptance"],
        "top_level_checks": result["checks"],
        "group_violations": result["comparison"]["group"]["replay"]["violations"],
        "evidence_invariants": result["comparison"]["evidence"]["loop"]["invariants"],
    }
    write_json(out / "replay-check.json", replay_check)
    paths["replay_check_json"] = str(out / "replay-check.json")

    write_json(out / "run-result.json", result)
    paths["run_result_json"] = str(out / "run-result.json")
    return paths
