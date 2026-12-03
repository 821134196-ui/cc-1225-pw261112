"""确定性本地样本生成器。

生成的数据目录包含：
- inventory.json      主机清单（角色 /  owner / 可用区）
- target_state.json   目标状态键目录 + 目标修订历史（含一次全站批量修订）
- exceptions.json     临时维护例外记录（带生效/到期时间与授权值）
- samples.json        主机采样（ok / partial / failed，含逐键缺失与错误、历史采样）
- ground_truth.json   仿真真值（仅回放与补采模拟使用；对账引擎禁止读取）
- manifest.json       种子、基准时间、场景标签与预期判定（供自检/测试）

所有场景时间都围绕基准时间 AS_OF = 2026-12-04T09:00:00Z 编排，
保证“例外到期 / 即将到期 / 尚未生效 / 批量修订生效”等边界可复现。
"""
from __future__ import annotations

import random
from datetime import timedelta
from pathlib import Path
from typing import Any

from .model import iso_ts, parse_ts, write_json

SEED_DEFAULT = 20261204
AS_OF = "2026-12-04T09:00:00Z"
BATCH_COLLECTED_AT = "2026-12-04T08:30:00Z"
PRIOR_COLLECTED_AT = "2026-12-03T08:31:00Z"
RECOLLECT_AT = "2026-12-04T09:20:00Z"

# 目标配置键目录。target 为 AS_OF 时刻的当前目标；baseline 为 2026-11-01
# 基线修订中的值（批量修订 rev-batch-20261203 改了其中两项）。
TARGET_KEYS: list[dict[str, Any]] = [
    {"key": "network.ip_forward", "type": "int", "target": 0, "baseline": 0,
     "description": "内核 IPv4 转发开关"},
    {"key": "ssh.permit_root_login", "type": "str", "target": "no", "baseline": "no",
     "description": "SSH 是否允许 root 直接登录"},
    {"key": "ssh.password_authentication", "type": "str", "target": "no", "baseline": "no",
     "description": "SSH 是否允许密码认证"},
    {"key": "tls.min_version", "type": "str", "target": "TLSv1.3", "baseline": "TLSv1.2",
     "description": "TLS 最低协议版本"},
    {"key": "agent.version", "type": "str", "target": "2.4.1", "baseline": "2.4.0",
     "description": "配置代理 agent 版本"},
    {"key": "nginx.worker_processes", "type": "str", "target": "auto", "baseline": "auto",
     "description": "Nginx worker 进程数"},
    {"key": "nginx.worker_connections", "type": "int", "target": 1024, "baseline": 1024,
     "description": "Nginx 单个 worker 最大连接数"},
    {"key": "logging.level", "type": "str", "target": "info", "baseline": "info",
     "description": "服务日志级别"},
]

REVISIONS: list[dict[str, Any]] = [
    {
        "revision_id": "rev-baseline-20261101",
        "effective_at": "2026-11-01T00:00:00Z",
        "kind": "baseline",
        "title": "目标状态基线（2026-11 版）",
        "operator": "config-catalog",
        "changes": {item["key"]: item["baseline"] for item in TARGET_KEYS},
    },
    {
        "revision_id": "rev-batch-20261203-tls-agent",
        "effective_at": "2026-12-03T00:00:00Z",
        "kind": "batch",
        "title": "批量修订：全站 TLS 最低版本升至 TLSv1.3、配置代理升至 2.4.1",
        "operator": "release-bot",
        "scope": "fleet",
        "changes": {
            "tls.min_version": "TLSv1.3",
            "agent.version": "2.4.1",
        },
    },
]

# 主机清单（顺序即组内顺序）。
HOSTS: list[dict[str, str]] = [
    {"host_id": "web-01", "role": "web", "hostname": "web-01.prod.local", "ip": "10.10.1.11", "zone": "az-a", "owner": "web-platform", "env": "prod"},
    {"host_id": "web-02", "role": "web", "hostname": "web-02.prod.local", "ip": "10.10.1.12", "zone": "az-a", "owner": "web-platform", "env": "prod"},
    {"host_id": "web-03", "role": "web", "hostname": "web-03.prod.local", "ip": "10.10.1.13", "zone": "az-b", "owner": "web-platform", "env": "prod"},
    {"host_id": "web-04", "role": "web", "hostname": "web-04.prod.local", "ip": "10.10.1.14", "zone": "az-b", "owner": "web-platform", "env": "prod"},
    {"host_id": "db-01", "role": "db", "hostname": "db-01.prod.local", "ip": "10.20.2.21", "zone": "az-a", "owner": "data-platform", "env": "prod"},
    {"host_id": "db-02", "role": "db", "hostname": "db-02.prod.local", "ip": "10.20.2.22", "zone": "az-c", "owner": "data-platform", "env": "prod"},
    {"host_id": "db-03", "role": "db", "hostname": "db-03.prod.local", "ip": "10.20.2.23", "zone": "az-c", "owner": "sre-security", "env": "prod"},
    {"host_id": "cache-01", "role": "cache", "hostname": "cache-01.prod.local", "ip": "10.30.3.31", "zone": "az-a", "owner": "middleware", "env": "prod"},
    {"host_id": "cache-02", "role": "cache", "hostname": "cache-02.prod.local", "ip": "10.30.3.32", "zone": "az-b", "owner": "middleware", "env": "prod"},
    {"host_id": "cache-03", "role": "cache", "hostname": "cache-03.prod.local", "ip": "10.30.3.33", "zone": "az-c", "owner": "middleware", "env": "prod"},
    {"host_id": "mq-01", "role": "mq", "hostname": "mq-01.prod.local", "ip": "10.40.4.41", "zone": "az-a", "owner": "middleware", "env": "prod"},
    {"host_id": "mq-02", "role": "mq", "hostname": "mq-02.prod.local", "ip": "10.40.4.42", "zone": "az-b", "owner": "middleware", "env": "prod"},
    {"host_id": "api-01", "role": "api", "hostname": "api-01.prod.local", "ip": "10.50.5.51", "zone": "az-a", "owner": "api-platform", "env": "prod"},
    {"host_id": "lb-01", "role": "lb", "hostname": "lb-01.prod.local", "ip": "10.60.6.61", "zone": "az-c", "owner": "net-ops", "env": "prod"},
    {"host_id": "worker-01", "role": "worker", "hostname": "worker-01.prod.local", "ip": "10.70.7.71", "zone": "az-b", "owner": "compute", "env": "prod"},
    {"host_id": "worker-02", "role": "worker", "hostname": "worker-02.prod.local", "ip": "10.70.7.72", "zone": "az-b", "owner": "compute", "env": "prod"},
]

# 临时例外记录。窗口为 [valid_from, expires_at)；到期时刻即失效。
EXCEPTIONS: list[dict[str, Any]] = [
    {
        "exception_id": "EX-MAINT-071",
        "host_id": "web-03",
        "keys": ["nginx.worker_processes"],
        "granted": {"nginx.worker_processes": "1"},
        "reason": "Nginx 版本升级期间以单 worker 维护模式运行",
        "owner": "web-platform",
        "issued_at": "2026-12-01T02:00:00Z",
        "valid_from": "2026-12-01T08:00:00Z",
        "expires_at": "2026-12-10T18:00:00Z",
        "status": "approved",
    },
    {
        "exception_id": "EX-MAINT-074",
        "host_id": "db-01",
        "keys": ["tls.min_version"],
        "granted": {"tls.min_version": "TLSv1.2"},
        "reason": "旧版监控客户端兼容窗口，维护期内保留 TLS1.2",
        "owner": "data-platform",
        "issued_at": "2026-12-02T01:00:00Z",
        "valid_from": "2026-12-02T00:00:00Z",
        "expires_at": "2026-12-05T12:00:00Z",
        "status": "approved",
    },
    {
        "exception_id": "EX-MAINT-075",
        "host_id": "db-03",
        "keys": ["tls.min_version"],
        "granted": {"tls.min_version": "TLSv1.2"},
        "reason": "跨机房灾备演练 break-glass，临时放行旧 TLS",
        "owner": "sre-security",
        "issued_at": "2026-12-03T18:00:00Z",
        "valid_from": "2026-12-03T20:00:00Z",
        "expires_at": "2026-12-06T20:00:00Z",
        "status": "approved",
    },
    {
        "exception_id": "EX-MAINT-079",
        "host_id": "mq-02",
        "keys": ["agent.version"],
        "granted": {"agent.version": "2.4.0"},
        "reason": "消息队列代理升级冻结，等待灰度发布窗口",
        "owner": "middleware",
        "issued_at": "2026-12-01T20:00:00Z",
        "valid_from": "2026-12-02T00:00:00Z",
        "expires_at": "2026-12-12T00:00:00Z",
        "status": "approved",
    },
    {
        "exception_id": "EX-MAINT-080",
        "host_id": "lb-01",
        "keys": ["nginx.worker_connections"],
        "granted": {"nginx.worker_connections": 2048},
        "reason": "负载均衡连接数压测维护（计划 12-10 开始）",
        "owner": "net-ops",
        "issued_at": "2026-12-03T10:00:00Z",
        "valid_from": "2026-12-10T00:00:00Z",
        "expires_at": "2026-12-11T00:00:00Z",
        "status": "approved",
    },
    {
        "exception_id": "EX-MAINT-058",
        "host_id": "web-04",
        "keys": ["logging.level"],
        "granted": {"logging.level": "debug"},
        "reason": "线上故障排查临时开启 debug 日志",
        "owner": "web-platform",
        "issued_at": "2026-11-19T09:00:00Z",
        "valid_from": "2026-11-20T00:00:00Z",
        "expires_at": "2026-11-27T23:59:00Z",
        "status": "approved",
    },
    {
        "exception_id": "EX-MAINT-066",
        "host_id": "db-02",
        "keys": ["ssh.permit_root_login"],
        "granted": {"ssh.permit_root_login": "yes"},
        "reason": "数据库紧急迁移期间临时允许 root SSH",
        "owner": "data-platform",
        "issued_at": "2026-11-23T14:00:00Z",
        "valid_from": "2026-11-24T00:00:00Z",
        "expires_at": "2026-11-28T12:00:00Z",
        "status": "approved",
    },
    {
        "exception_id": "EX-MAINT-055",
        "host_id": "worker-02",
        "keys": ["network.ip_forward"],
        "granted": {"network.ip_forward": 1},
        "reason": "容器网络切换期间临时开启 IPv4 转发",
        "owner": "net-ops",
        "issued_at": "2026-11-14T10:00:00Z",
        "valid_from": "2026-11-15T00:00:00Z",
        "expires_at": "2026-11-20T00:00:00Z",
        "status": "approved",
    },
]

_ALL_KEYS = [item["key"] for item in TARGET_KEYS]

# 每台主机的场景编排。overrides 是仿真真值相对当前目标的实际偏差；
# missing_keys / errors 描述本次采样的观测缺口；prior 表示附带昨日采样。
SCENARIOS: list[dict[str, Any]] = [
    {
        "host_id": "web-01", "status": "ok", "overrides": {},
        "tags": ["compliant"],
        "description": "全量采样成功，所有配置项与当前目标一致。",
        "expect": {"needs_action": False, "classification": "compliant", "set_keys": [], "recollect": False, "review": False},
    },
    {
        "host_id": "web-02", "status": "ok",
        "overrides": {"nginx.worker_connections": 512},
        "tags": ["confirmed_drift"],
        "description": "worker 连接数被改为 512，无任何例外覆盖，属确认的未授权偏离。",
        "expect": {"needs_action": True, "classification": "drift_unauthorized",
                   "set_keys": ["nginx.worker_connections"], "recollect": False, "review": False},
    },
    {
        "host_id": "web-03", "status": "ok",
        "overrides": {"nginx.worker_processes": "1"},
        "tags": ["active_exception_protected"],
        "description": "有效维护例外 EX-MAINT-071 授权单 worker 模式（至 12-10），实测值与授权一致。",
        "expect": {"needs_action": False, "classification": "authorized_exception",
                   "set_keys": [], "recollect": False, "review": False,
                   "protected_keys": ["nginx.worker_processes"]},
    },
    {
        "host_id": "web-04", "status": "ok",
        "overrides": {"logging.level": "debug"},
        "tags": ["expired_exception_drift"],
        "description": "debug 日志例外 EX-MAINT-058 已于 11-27 到期，但主机仍停留在 debug。",
        "expect": {"needs_action": True, "classification": "expired_exception_drift",
                   "set_keys": ["logging.level"], "recollect": False, "review": False},
    },
    {
        "host_id": "db-01", "status": "ok",
        "overrides": {"tls.min_version": "TLSv1.2"},
        "tags": ["active_exception_expiring_soon"],
        "description": "有效例外 EX-MAINT-074 授权保留 TLS1.2，将于 12-05 12:00 到期（基准时刻后约 27 小时）。",
        "expect": {"needs_action": False, "classification": "authorized_exception",
                   "set_keys": [], "recollect": False, "review": False,
                   "protected_keys": ["tls.min_version"], "watch_exception": "EX-MAINT-074"},
    },
    {
        "host_id": "db-02", "status": "ok",
        "overrides": {"ssh.permit_root_login": "yes"},
        "tags": ["expired_exception_drift"],
        "description": "root SSH 例外 EX-MAINT-066 已于 11-28 到期，root 登录仍为 yes。",
        "expect": {"needs_action": True, "classification": "expired_exception_drift",
                   "set_keys": ["ssh.permit_root_login"], "recollect": False, "review": False},
    },
    {
        "host_id": "db-03", "status": "ok",
        "overrides": {"tls.min_version": "TLSv1.0"},
        "tags": ["exception_grant_conflict"],
        "description": "有效例外 EX-MAINT-075 授权 TLSv1.2，但实测为更弱的 TLSv1.0：例外不能为实际值背书，需人工复核，禁止自动覆盖。",
        "expect": {"needs_action": True, "classification": "exception_conflict",
                   "set_keys": [], "recollect": False, "review": True,
                   "protected_keys": ["tls.min_version"]},
    },
    {
        "host_id": "cache-01", "status": "partial",
        "overrides": {"logging.level": "debug", "agent.version": "2.3.0"},
        "missing_keys": ["agent.version"],
        "errors": [{"scope": "key", "key": "agent.version", "code": "KEY_READ_TIMEOUT",
                    "message": "读取 agent.version 超时（30s），该项未出现在采样中"}],
        "prior": True,
        "recollect": "ok",
        "tags": ["partial_collection", "last_known_drift"],
        "description": "局部采集失败：agent.version 缺失；昨日采样显示其为 2.3.0（旧偏离），缺失不能视为已恢复；另有确认的 logging.level=debug 偏离。",
        "expect": {"needs_action": True, "classification": "partial_collection_with_drift",
                   "set_keys": ["logging.level"], "recollect": True, "review": False,
                   "unknown_keys": ["agent.version"]},
    },
    {
        "host_id": "cache-02", "status": "failed",
        "overrides": {"network.ip_forward": 1, "ssh.password_authentication": "yes"},
        "errors": [{"scope": "host", "key": None, "code": "HOST_UNREACHABLE",
                    "message": "agent 端口 9100 连接被拒绝，整主机采集失败"}],
        "prior": True,
        "recollect": "failed",
        "tags": ["collection_failure", "last_known_drift"],
        "description": "整主机采集失败，本次无任何配置证据；昨日采样显示 ip_forward=1、password_auth=yes，不能判定已恢复。",
        "expect": {"needs_action": True, "classification": "collection_failed",
                   "set_keys": [], "recollect": True, "review": False,
                   "unknown_keys": _ALL_KEYS},
    },
    {
        "host_id": "cache-03", "status": "partial",
        "overrides": {},
        "missing_keys": ["logging.level"],
        "errors": [{"scope": "key", "key": "logging.level", "code": "KEY_UNSUPPORTED",
                    "message": "当前采集器版本不支持 logging.level 的批量读取"}],
        "recollect": "ok",
        "tags": ["partial_collection_unverified_compliant"],
        "description": "仅 logging.level 采集缺失；仿真真值为 info（本已合规），但证据缺失仍须补采验证，不能直接判合规。",
        "expect": {"needs_action": True, "classification": "collection_gap",
                   "set_keys": [], "recollect": True, "review": False,
                   "unknown_keys": ["logging.level"]},
    },
    {
        "host_id": "mq-01", "status": "ok",
        "overrides": {"agent.version": "2.4.0"},
        "tags": ["batch_revision_drift"],
        "description": "批量修订 rev-batch-20261203 将 agent.version 目标提升到 2.4.1，主机仍为旧基线 2.4.0。",
        "expect": {"needs_action": True, "classification": "drift_unauthorized",
                   "set_keys": ["agent.version"], "recollect": False, "review": False},
    },
    {
        "host_id": "mq-02", "status": "ok",
        "overrides": {"agent.version": "2.4.0"},
        "tags": ["active_exception_protected", "batch_revision"],
        "description": "同样停留在 2.4.0，但有效例外 EX-MAINT-079 明确授权升级冻结（至 12-12），批量修订不得冲掉该例外。",
        "expect": {"needs_action": False, "classification": "authorized_exception",
                   "set_keys": [], "recollect": False, "review": False,
                   "protected_keys": ["agent.version"]},
    },
    {
        "host_id": "api-01", "status": "ok", "overrides": {},
        "tags": ["compliant"],
        "description": "全量合规主机。",
        "expect": {"needs_action": False, "classification": "compliant", "set_keys": [], "recollect": False, "review": False},
    },
    {
        "host_id": "lb-01", "status": "ok",
        "overrides": {"nginx.worker_connections": 2048},
        "tags": ["pending_exception_not_active"],
        "description": "例外 EX-MAINT-080 要到 12-10 才生效；基准时刻它尚不是有效例外，当前 2048 属未授权偏离，应纠正。",
        "expect": {"needs_action": True, "classification": "pending_exception_drift",
                   "set_keys": ["nginx.worker_connections"], "recollect": False, "review": False},
    },
    {
        "host_id": "worker-01", "status": "ok",
        "overrides": {"ssh.permit_root_login": "yes", "nginx.worker_connections": 2048},
        "tags": ["multi_drift"],
        "description": "同一主机存在两项无例外覆盖的确认偏离。",
        "expect": {"needs_action": True, "classification": "drift_unauthorized",
                   "set_keys": ["ssh.permit_root_login", "nginx.worker_connections"],
                   "recollect": False, "review": False},
    },
    {
        "host_id": "worker-02", "status": "ok", "overrides": {},
        "tags": ["expired_exception_already_remediated"],
        "description": "例外 EX-MAINT-055 已到期且主机已把 ip_forward 恢复为 0：例外记录存在但当前无偏离，无需动作。",
        "expect": {"needs_action": False, "classification": "compliant", "set_keys": [], "recollect": False, "review": False},
    },
]

TIME_TRAVEL_CHECKS = [
    {
        "at": "2026-12-05T13:00:00Z",
        "expect_hosts": ["db-01"],
        "note": "EX-MAINT-074 于 2026-12-05T12:00Z 到期；推进 1 小时后 db-01 的 TLS 偏离应从“授权”翻转为“到期未纠正”，需要动作。",
    },
]


def generate_sample(data_dir: str | Path, seed: int = SEED_DEFAULT) -> dict[str, Any]:
    """在 data_dir 下生成全套本地样本，返回 manifest 内容。"""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)

    current_target = {item["key"]: item["target"] for item in TARGET_KEYS}
    base_collected = parse_ts(BATCH_COLLECTED_AT)

    inventory_doc = {
        "doc": "主机清单",
        "as_of": AS_OF,
        "hosts": HOSTS,
    }
    target_doc = {
        "doc": "目标状态（期望配置）与修订历史；对账时按 effective_at 折叠修订",
        "as_of": AS_OF,
        "key_catalog": TARGET_KEYS,
        "revisions": REVISIONS,
    }
    exceptions_doc = {
        "doc": "临时维护例外记录；有效期为 [valid_from, expires_at)",
        "as_of": AS_OF,
        "exceptions": EXCEPTIONS,
    }

    host_index = {h["host_id"]: h for h in HOSTS}
    samples: list[dict[str, Any]] = []
    truth: dict[str, Any] = {}
    scenario_manifest: list[dict[str, Any]] = []

    for index, sc in enumerate(SCENARIOS):
        host_id = sc["host_id"]
        host = host_index[host_id]

        # 仿真真值：目标值 + 场景偏差（回放/补采模拟的唯一真相来源）。
        actual_config = dict(current_target)
        actual_config.update(sc.get("overrides", {}))
        truth[host_id] = {
            "host_id": host_id,
            "config": actual_config,
            "recollect_status": sc.get("recollect"),  # None | "ok" | "failed"
            "scenario_tags": sc["tags"],
        }

        status = sc["status"]
        if status == "failed":
            missing_keys = list(_ALL_KEYS)
            errors = sc.get("errors") or [{
                "scope": "host", "key": None, "code": "HOST_UNREACHABLE",
                "message": "采集代理不可达",
            }]
        else:
            missing_keys = list(sc.get("missing_keys", []))
            errors = sc.get("errors", [])

        sample_config = {
            key: actual_config[key]
            for key in _ALL_KEYS
            if key not in set(missing_keys)
        }

        collected_dt = base_collected + timedelta(seconds=rng.randint(0, 1400) + index * 37)
        sample_doc: dict[str, Any] = {
            "host_id": host_id,
            "status": status,
            "collected_at": iso_ts(collected_dt),
            "collector": "host-agent/2.4.1",
            "config": sample_config,
            "missing_keys": missing_keys,
            "collection_errors": errors,
        }

        if sc.get("prior"):
            sample_doc["prior_sample"] = {
                "collected_at": PRIOR_COLLECTED_AT,
                "collector": "host-agent/2.4.0",
                "status": "ok",
                "config": dict(actual_config),
                "note": "昨日例行采样；仅作为缺失键的历史线索，不替代当前证据",
            }

        samples.append(sample_doc)
        scenario_manifest.append({
            "host_id": host_id,
            "role": host["role"],
            "tags": sc["tags"],
            "description": sc["description"],
            "expect": sc["expect"],
        })

    samples_doc = {
        "doc": "主机配置采样（证据）；status=ok|partial|failed",
        "batch_collected_at": BATCH_COLLECTED_AT,
        "as_of": AS_OF,
        "hosts": samples,
    }
    truth_doc = {
        "warning": "仿真真值，仅供变更回放与补采模拟；对账引擎只允许读取 target_state/exceptions/samples 三个证据文件",
        "as_of": AS_OF,
        "recollect_simulated_at": RECOLLECT_AT,
        "hosts": truth,
    }
    manifest = {
        "tool": "config-reconcile-demo",
        "seed": seed,
        "as_of": AS_OF,
        "batch_collected_at": BATCH_COLLECTED_AT,
        "generated_files": [
            "inventory.json", "target_state.json", "exceptions.json",
            "samples.json", "ground_truth.json", "manifest.json",
        ],
        "time_travel_checks": TIME_TRAVEL_CHECKS,
        "scenarios": scenario_manifest,
    }

    write_json(data_dir / "inventory.json", inventory_doc)
    write_json(data_dir / "target_state.json", target_doc)
    write_json(data_dir / "exceptions.json", exceptions_doc)
    write_json(data_dir / "samples.json", samples_doc)
    write_json(data_dir / "ground_truth.json", truth_doc)
    write_json(data_dir / "manifest.json", manifest)
    return manifest
