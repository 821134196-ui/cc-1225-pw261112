# 配置对账报告：目标状态 × 主机采样 × 临时例外

- 对账基准时间（as-of）：**2026-12-04T09:00:00Z**
- 样本批次时间：2026-12-04T08:30:00Z
- 报告运行时刻（UTC，容器时钟）：2026-12-03T16:47:47Z
- 数据目录：`/workspace/data/sample`
- 工具：`python -m reconcile.cli all`（纯标准库，确定性样本）

## 1. 总体结论

- 纳管主机 **16** 台：**需要动作 10 台**，无需动作 6 台。
- 共评估配置键 128 项；键状态分布：`authorized_drift`=3，`compliant`=106，`drift_unauthorized`=8，`exception_grant_mismatch`=1，`unknown`=10。
- 第一波动作分布：重新采集取证 **3**，人工复核例外冲突 **1**，下发目标配置 **8**，例外到期跟踪 **1**。
- 基准时刻处于有效期的例外 **4** 条：`EX-MAINT-071`、`EX-MAINT-074`、`EX-MAINT-075`、`EX-MAINT-079`。

**关键判定原则在本批样本上的体现：**
- `cache-01` / `cache-02` / `cache-03` 存在采集缺失或失败，均判定为**证据未知并要求补采**，没有任何一台被当作“配置已恢复”；其中 cache-01 的缺失键在昨日采样中本就偏离（2.3.0）。
- `web-03`、`db-01`、`mq-02` 的偏离落在有效维护例外的授权值内 → **不产生纠正动作**，其中 db-01 例外约 27 小时后到期，已给出到期跟踪咨询。
- `db-03` 虽有有效例外，但实测 TLSv1.0 与授权值 TLSv1.2 冲突 → 转**人工复核**，自动计划不写入。
- `web-04`、`db-02` 的例外已到期且配置仍停留在维护值 → 判定未授权偏离并下发纠正；`worker-02` 的到期例外对应的配置已恢复 → 合规、无动作。
- 批量修订 `rev-batch-20261203-tls-agent` 把 TLS 最低版本升到 1.3、agent 升到 2.4.1；`mq-01` 因仍为 2.4.0 被判定偏离，而 `mq-02` 因有效冻结例外受保护。

### 验收检查

| 检查项 | 结果 | 说明 |
|---|---|---|
| 16 个场景的预期判定全部与引擎一致 | ✅ 通过 | 16/16 通过 |
| 采集缺失/失败主机均未被判定合规，且都生成补采动作 | ✅ 通过 | cache-01 / cache-02 / cache-03 的未知键保持 unknown 并触发 recollect |
| 按证据处理的全部回放写入均未触及有效例外保护键 | ✅ 通过 | 证据策略违规写入 0 处；保护键状态变化 0 处 |
| 回放后所有与授权值一致的有效例外仍保持授权值 | ✅ 通过 | EX-MAINT-071.nginx.worker_processes='1'保持；EX-MAINT-074.tls.min_version='TLSv1.2'保持；EX-MAINT-079.agent.version='2.4.0'保持 |
| 负面对照：整组纠正回放确实误覆盖至少 4 条有效例外（校验有牙齿） | ✅ 通过 | 整组策略命中例外 ['EX-MAINT-071', 'EX-MAINT-074', 'EX-MAINT-075', 'EX-MAINT-079']，共 4 处保护键改写 |
| 时间推进到例外到期后，db-01 判定翻转为到期未纠正 | ✅ 通过 | 2026-12-05T13:00Z 重跑：db-01 产生 DRIFT_EXCEPTION_EXPIRED 的 set 动作 |
| 补采闭环抓到缺失键背后的旧漂移（cache-01 agent.version 2.3.0）并修复 | ✅ 通过 | 第二波修复记录：cache-01.agent.version 2.3.0→2.4.1 |

## 2. 每台主机是否需要动作（总表）

| 主机 | 角色 | 采样状态 | 对账分类 | 需要动作 | 动作（类型/键/原因） | 依据摘要 |
|---|---|---|---|---|---|---|
| `web-01` | web | ok | 合规 | 否 | — | 采样 ok@08:46；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent` |
| `web-02` | web | ok | 未授权偏离 | **是** | 下发目标配置 `nginx.worker_connections`（偏离，无任何例外覆盖） | 采样 ok@08:30；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent` |
| `web-03` | web | ok | 有效例外保护中 | 否 | — | 采样 ok@08:43；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent`；例外 `EX-MAINT-071` |
| `web-04` | web | ok | 例外到期仍漂移 | **是** | 下发目标配置 `logging.level`（偏离；覆盖例外已到期） | 采样 ok@08:34；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent`；例外 `EX-MAINT-058` |
| `db-01` | db | ok | 有效例外保护中 | 否 | — | 采样 ok@08:39；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent`；例外 `EX-MAINT-074` |
| `db-02` | db | ok | 例外到期仍漂移 | **是** | 下发目标配置 `ssh.permit_root_login`（偏离；覆盖例外已到期） | 采样 ok@08:38；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent`；例外 `EX-MAINT-066` |
| `db-03` | db | ok | 例外授权值冲突 | **是** | 人工复核例外冲突 `tls.min_version`（偏离且实测值与例外授权值冲突） | 采样 ok@08:37；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent`；例外 `EX-MAINT-075` |
| `cache-01` | cache | partial | 局部采集缺失且有确认偏离 | **是** | 下发目标配置 `logging.level`（偏离，无任何例外覆盖）<br>重新采集取证（1 键）（当前采样缺少该键，状态未知） | 采样 partial@08:52；含昨日采样；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent` |
| `cache-02` | cache | failed | 整主机采集失败 | **是** | 重新采集取证（8 键）（整主机采集失败，状态未知） | 采样 failed@08:54；含昨日采样；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent` |
| `cache-03` | cache | partial | 采集缺失待补采 | **是** | 重新采集取证（1 键）（当前采样缺少该键，状态未知） | 采样 partial@08:42；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent` |
| `mq-01` | mq | ok | 未授权偏离 | **是** | 下发目标配置 `agent.version`（偏离，无任何例外覆盖） | 采样 ok@08:48；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent` |
| `mq-02` | mq | ok | 有效例外保护中 | 否 | — | 采样 ok@08:42；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent`；例外 `EX-MAINT-079` |
| `api-01` | api | ok | 合规 | 否 | — | 采样 ok@08:56；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent` |
| `lb-01` | lb | ok | 例外未生效即漂移 | **是** | 下发目标配置 `nginx.worker_connections`（偏离；覆盖例外尚未生效） | 采样 ok@08:59；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent`；例外 `EX-MAINT-080` |
| `worker-01` | worker | ok | 未授权偏离 | **是** | 下发目标配置 `ssh.permit_root_login`（偏离，无任何例外覆盖）<br>下发目标配置 `nginx.worker_connections`（偏离，无任何例外覆盖） | 采样 ok@08:50；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent` |
| `worker-02` | worker | ok | 合规 | 否 | — | 采样 ok@08:39；目标修订 `rev-baseline-20261101`；目标修订 `rev-batch-20261203-tls-agent`；例外 `EX-MAINT-055` |

## 3. 逐主机判定依据明细

### web-01（web / web-platform / az-a）— ✅ 合规

- 采样：`ok` @ 2026-12-04T08:46:44Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **结论：当前无需纠正动作。**

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:46 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:46 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:46 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:46 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:46 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:46 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:46 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:46 |

### web-02（web / web-platform / az-a）— ❌ 未授权偏离

- 采样：`ok` @ 2026-12-04T08:30:53Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **动作：下发目标配置** `nginx.worker_connections`：实测 `512` → 目标 `1024`；原因：偏离，无任何例外覆盖。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:30 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:30 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:30 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:30 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:30 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:30 |
| `nginx.worker_connections` | `1024` | `512` | ❌ 未授权偏离<br>偏离，无任何例外覆盖 | 目标←修订 `rev-baseline-20261101`；采样 08:30 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:30 |

### web-03（web / web-platform / az-b）— 🛡️ 有效例外保护中

- 采样：`ok` @ 2026-12-04T08:43:16Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **结论：当前无需纠正动作。**

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:43 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:43 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:43 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:43 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:43 |
| `nginx.worker_processes` | `auto` | `1` | 🛡️ 有效例外保护<br>偏离，但在有效例外授权范围内 | 目标←修订 `rev-baseline-20261101`；采样 08:43；有效例外 `EX-MAINT-071` 授权 `{"nginx.worker_processes": "1"}`；偏离发生在有效维护例外窗口内且与授权状态一致，本次不纠正 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:43 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:43 |

### web-04（web / web-platform / az-b）— ❌ 例外到期仍漂移

- 采样：`ok` @ 2026-12-04T08:34:40Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **动作：下发目标配置** `logging.level`：实测 `debug` → 目标 `info`；原因：偏离；覆盖例外已到期；关联例外 `EX-MAINT-058`。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:34 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:34 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:34 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:34 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:34 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:34 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:34 |
| `logging.level` | `info` | `debug` | ❌ 未授权偏离<br>偏离；覆盖例外已到期 | 目标←修订 `rev-baseline-20261101`；采样 08:34；例外 `EX-MAINT-058`（expired）：例外已到期，不再覆盖当前偏离 |

### db-01（db / data-platform / az-a）— 🛡️ 有效例外保护中

- 采样：`ok` @ 2026-12-04T08:39:26Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **结论：当前无需纠正动作。**
- 🔔 咨询：例外 EX-MAINT-074 将于 2026-12-05T12:00:00Z 到期（约 27.0 小时后），到期后覆盖的偏离将转为待纠正。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.2` | 🛡️ 有效例外保护<br>偏离，但在有效例外授权范围内 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:39；有效例外 `EX-MAINT-074` 授权 `{"tls.min_version": "TLSv1.2"}`；偏离发生在有效维护例外窗口内且与授权状态一致，本次不纠正 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:39 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |

### db-02（db / data-platform / az-c）— ❌ 例外到期仍漂移

- 采样：`ok` @ 2026-12-04T08:38:58Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **动作：下发目标配置** `ssh.permit_root_login`：实测 `yes` → 目标 `no`；原因：偏离；覆盖例外已到期；关联例外 `EX-MAINT-066`。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:38 |
| `ssh.permit_root_login` | `no` | `yes` | ❌ 未授权偏离<br>偏离；覆盖例外已到期 | 目标←修订 `rev-baseline-20261101`；采样 08:38；例外 `EX-MAINT-066`（expired）：例外已到期，不再覆盖当前偏离 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:38 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:38 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:38 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:38 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:38 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:38 |

### db-03（db / sre-security / az-c）— ⚠️ 例外授权值冲突

- 采样：`ok` @ 2026-12-04T08:37:07Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **动作：人工复核例外冲突** `tls.min_version`；关联例外 `EX-MAINT-075`：实测 `TLSv1.0` 与授权值冲突，需例外 owner 裁决，回放计划不会自动写该键。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:37 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:37 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:37 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.0` | ⚠️ 例外授权冲突<br>偏离且实测值与例外授权值冲突 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:37；有效例外 `EX-MAINT-075` 授权 `{"tls.min_version": "TLSv1.2"}` ≠ 实测 `TLSv1.0`；有效例外的授权值与实测不一致；例外不能为该实际值背书，需人工复核，自动计划不得写入该键 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:37 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:37 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:37 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:37 |

### cache-01（cache / middleware / az-a）— ⚠️ 局部采集缺失且有确认偏离

- 采样：`partial` @ 2026-12-04T08:52:20Z，采集器 `host-agent/2.4.1`，缺失键 1 个，错误 1 条，附带昨日采样。
- **动作：下发目标配置** `logging.level`：实测 `debug` → 目标 `info`；原因：偏离，无任何例外覆盖。
- **动作：重新采集取证**（范围：`agent.version`）；原因：当前采样缺少该键，状态未知。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:52 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:52 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:52 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:52 |
| `agent.version` | `2.4.1` | **缺失(未知)**<br>历史线索 `2.3.0`（昨日偏离 @ 08:31） | ❓ 证据缺失(未知)<br>当前采样缺少该键，状态未知 | 目标←修订 `rev-batch-20261203-tls-agent`；采集缺口(partial:KEY_READ_TIMEOUT)；昨日采样 08:31=`2.3.0`，昨日即偏离（线索） |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:52 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:52 |
| `logging.level` | `info` | `debug` | ❌ 未授权偏离<br>偏离，无任何例外覆盖 | 目标←修订 `rev-baseline-20261101`；采样 08:52 |

### cache-02（cache / middleware / az-b）— ⛔ 整主机采集失败

- 采样：`failed` @ 2026-12-04T08:54:03Z，采集器 `host-agent/2.4.1`，缺失键 8 个，错误 1 条，附带昨日采样。
- **动作：重新采集取证**（范围：全主机（采集通道失败））；原因：整主机采集失败，状态未知。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | **缺失(未知)**<br>历史线索 `1`（昨日偏离 @ 08:31） | ❓ 证据缺失(未知)<br>整主机采集失败，状态未知 | 目标←修订 `rev-baseline-20261101`；采集缺口(failed:HOST_UNREACHABLE)；昨日采样 08:31=`1`，昨日即偏离（线索） |
| `ssh.permit_root_login` | `no` | **缺失(未知)**<br>历史线索 `no`（昨日一致 @ 08:31） | ❓ 证据缺失(未知)<br>整主机采集失败，状态未知 | 目标←修订 `rev-baseline-20261101`；采集缺口(failed:HOST_UNREACHABLE)；昨日采样 08:31=`no`（线索） |
| `ssh.password_authentication` | `no` | **缺失(未知)**<br>历史线索 `yes`（昨日偏离 @ 08:31） | ❓ 证据缺失(未知)<br>整主机采集失败，状态未知 | 目标←修订 `rev-baseline-20261101`；采集缺口(failed:HOST_UNREACHABLE)；昨日采样 08:31=`yes`，昨日即偏离（线索） |
| `tls.min_version` | `TLSv1.3` | **缺失(未知)**<br>历史线索 `TLSv1.3`（昨日一致 @ 08:31） | ❓ 证据缺失(未知)<br>整主机采集失败，状态未知 | 目标←修订 `rev-batch-20261203-tls-agent`；采集缺口(failed:HOST_UNREACHABLE)；昨日采样 08:31=`TLSv1.3`（线索） |
| `agent.version` | `2.4.1` | **缺失(未知)**<br>历史线索 `2.4.1`（昨日一致 @ 08:31） | ❓ 证据缺失(未知)<br>整主机采集失败，状态未知 | 目标←修订 `rev-batch-20261203-tls-agent`；采集缺口(failed:HOST_UNREACHABLE)；昨日采样 08:31=`2.4.1`（线索） |
| `nginx.worker_processes` | `auto` | **缺失(未知)**<br>历史线索 `auto`（昨日一致 @ 08:31） | ❓ 证据缺失(未知)<br>整主机采集失败，状态未知 | 目标←修订 `rev-baseline-20261101`；采集缺口(failed:HOST_UNREACHABLE)；昨日采样 08:31=`auto`（线索） |
| `nginx.worker_connections` | `1024` | **缺失(未知)**<br>历史线索 `1024`（昨日一致 @ 08:31） | ❓ 证据缺失(未知)<br>整主机采集失败，状态未知 | 目标←修订 `rev-baseline-20261101`；采集缺口(failed:HOST_UNREACHABLE)；昨日采样 08:31=`1024`（线索） |
| `logging.level` | `info` | **缺失(未知)**<br>历史线索 `info`（昨日一致 @ 08:31） | ❓ 证据缺失(未知)<br>整主机采集失败，状态未知 | 目标←修订 `rev-baseline-20261101`；采集缺口(failed:HOST_UNREACHABLE)；昨日采样 08:31=`info`（线索） |

### cache-03（cache / middleware / az-c）— ❓ 采集缺失待补采

- 采样：`partial` @ 2026-12-04T08:42:30Z，采集器 `host-agent/2.4.1`，缺失键 1 个，错误 1 条。
- **动作：重新采集取证**（范围：`logging.level`）；原因：当前采样缺少该键，状态未知。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:42 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:42 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |
| `logging.level` | `info` | **缺失(未知)** | ❓ 证据缺失(未知)<br>当前采样缺少该键，状态未知 | 目标←修订 `rev-baseline-20261101`；采集缺口(partial:KEY_UNSUPPORTED) |

### mq-01（mq / middleware / az-a）— ❌ 未授权偏离

- 采样：`ok` @ 2026-12-04T08:48:51Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **动作：下发目标配置** `agent.version`：实测 `2.4.0` → 目标 `2.4.1`；原因：偏离，无任何例外覆盖。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:48 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:48 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:48 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:48 |
| `agent.version` | `2.4.1` | `2.4.0` | ❌ 未授权偏离<br>偏离，无任何例外覆盖 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:48 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:48 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:48 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:48 |

### mq-02（mq / middleware / az-b）— 🛡️ 有效例外保护中

- 采样：`ok` @ 2026-12-04T08:42:47Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **结论：当前无需纠正动作。**

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:42 |
| `agent.version` | `2.4.1` | `2.4.0` | 🛡️ 有效例外保护<br>偏离，但在有效例外授权范围内 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:42；有效例外 `EX-MAINT-079` 授权 `{"agent.version": "2.4.0"}`；偏离发生在有效维护例外窗口内且与授权状态一致，本次不纠正 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:42 |

### api-01（api / api-platform / az-a）— ✅ 合规

- 采样：`ok` @ 2026-12-04T08:56:13Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **结论：当前无需纠正动作。**

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:56 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:56 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:56 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:56 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:56 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:56 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:56 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:56 |

### lb-01（lb / net-ops / az-c）— ⏳ 例外未生效即漂移

- 采样：`ok` @ 2026-12-04T08:59:57Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **动作：下发目标配置** `nginx.worker_connections`：实测 `2048` → 目标 `1024`；原因：偏离；覆盖例外尚未生效；关联例外 `EX-MAINT-080`。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:59 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:59 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:59 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:59 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:59 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:59 |
| `nginx.worker_connections` | `1024` | `2048` | ❌ 未授权偏离<br>偏离；覆盖例外尚未生效 | 目标←修订 `rev-baseline-20261101`；采样 08:59；例外 `EX-MAINT-080`（pending）：例外尚未生效，当前偏离不受保护 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:59 |

### worker-01（worker / compute / az-b）— ❌ 未授权偏离

- 采样：`ok` @ 2026-12-04T08:50:04Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **动作：下发目标配置** `ssh.permit_root_login`：实测 `yes` → 目标 `no`；原因：偏离，无任何例外覆盖。
- **动作：下发目标配置** `nginx.worker_connections`：实测 `2048` → 目标 `1024`；原因：偏离，无任何例外覆盖。

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:50 |
| `ssh.permit_root_login` | `no` | `yes` | ❌ 未授权偏离<br>偏离，无任何例外覆盖 | 目标←修订 `rev-baseline-20261101`；采样 08:50 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:50 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:50 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:50 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:50 |
| `nginx.worker_connections` | `1024` | `2048` | ❌ 未授权偏离<br>偏离，无任何例外覆盖 | 目标←修订 `rev-baseline-20261101`；采样 08:50 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:50 |

### worker-02（worker / compute / az-b）— ✅ 合规

- 采样：`ok` @ 2026-12-04T08:39:58Z，采集器 `host-agent/2.4.1`，缺失键 0 个，错误 0 条。
- **结论：当前无需纠正动作。**

| 配置键 | 目标值 | 实测 / 线索 | 判定 | 依据 |
|---|---|---|---|---|
| `network.ip_forward` | `0` | `0` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |
| `ssh.permit_root_login` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |
| `ssh.password_authentication` | `no` | `no` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |
| `tls.min_version` | `TLSv1.3` | `TLSv1.3` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:39 |
| `agent.version` | `2.4.1` | `2.4.1` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-batch-20261203-tls-agent`；采样 08:39 |
| `nginx.worker_processes` | `auto` | `auto` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |
| `nginx.worker_connections` | `1024` | `1024` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |
| `logging.level` | `info` | `info` | ✅ 合规<br>实测与目标一致 | 目标←修订 `rev-baseline-20261101`；采样 08:39 |

## 4. 批量修订历史与影响

| 修订 ID | 生效时间 | 类型 | 标题 | 变更键 |
|---|---|---|---|---|
| `rev-baseline-20261101` | 2026-11-01T00:00:00Z | baseline | 目标状态基线（2026-11 版） | `network.ip_forward`→`0`，`ssh.permit_root_login`→`no`，`ssh.password_authentication`→`no`，`tls.min_version`→`TLSv1.2`，`agent.version`→`2.4.0`，`nginx.worker_processes`→`auto`，`nginx.worker_connections`→`1024`，`logging.level`→`info` |
| `rev-batch-20261203-tls-agent` | 2026-12-03T00:00:00Z | batch | 批量修订：全站 TLS 最低版本升至 TLSv1.3、配置代理升至 2.4.1 | `tls.min_version`→`TLSv1.3`，`agent.version`→`2.4.1` |

折叠规则：按 `effective_at` 升序应用所有 `<= as_of` 的修订；基线修订提供全量值，批量修订只覆盖变更键。因此 AS_OF 时刻 `tls.min_version=TLSv1.3`、`agent.version=2.4.1`。

## 5. 时间推进验证：例外到期后的判定翻转

以更晚的基准时间重新运行同一引擎（采样证据不变），验证到期例外不再提供保护：

| 推进到 | 预期翻转主机 | 实际结果 |
|---|---|---|
| 2026-12-05T13:00:00Z | `db-01` | ✅ `db-01` needs_action=True（例外到期仍漂移；set_config:tls.min_version@DRIFT_EXCEPTION_EXPIRED） |

## 6. 场景预期自检

样本 manifest 为每个场景写明了预期判定，引擎结果逐项核对：

| 主机 | 场景标签 | 预期 | 自检 | 不一致项 |
|---|---|---|---|---|
| `web-01` | compliant | needs_action=False / compliant | ✅ | — |
| `web-02` | confirmed_drift | needs_action=True / drift_unauthorized / set=nginx.worker_connections | ✅ | — |
| `web-03` | active_exception_protected | needs_action=False / authorized_exception | ✅ | — |
| `web-04` | expired_exception_drift | needs_action=True / expired_exception_drift / set=logging.level | ✅ | — |
| `db-01` | active_exception_expiring_soon | needs_action=False / authorized_exception | ✅ | — |
| `db-02` | expired_exception_drift | needs_action=True / expired_exception_drift / set=ssh.permit_root_login | ✅ | — |
| `db-03` | exception_grant_conflict | needs_action=True / exception_conflict / review | ✅ | — |
| `cache-01` | partial_collection, last_known_drift | needs_action=True / partial_collection_with_drift / set=logging.level / recollect | ✅ | — |
| `cache-02` | collection_failure, last_known_drift | needs_action=True / collection_failed / recollect | ✅ | — |
| `cache-03` | partial_collection_unverified_compliant | needs_action=True / collection_gap / recollect | ✅ | — |
| `mq-01` | batch_revision_drift | needs_action=True / drift_unauthorized / set=agent.version | ✅ | — |
| `mq-02` | active_exception_protected, batch_revision | needs_action=False / authorized_exception | ✅ | — |
| `api-01` | compliant | needs_action=False / compliant | ✅ | — |
| `lb-01` | pending_exception_not_active | needs_action=True / pending_exception_drift / set=nginx.worker_connections | ✅ | — |
| `worker-01` | multi_drift | needs_action=True / drift_unauthorized / set=ssh.permit_root_login,nginx.worker_connections | ✅ | — |
| `worker-02` | expired_exception_already_remediated | needs_action=False / compliant | ✅ | — |

## 7. 复现方式

```bash
python3 -m reconcile.cli all          # 重新生成样本 + 对账 + 两种策略回放 + 报告
python3 -m unittest discover -s tests -v   # 不变量与场景预期验收
```

产物：`out/reconciliation-report.json`（机读判定）、`out/strategy-comparison.md`（策略对比）、`out/replay-check.json` 与 `out/replay/<strategy>/`（事件流/最终状态/不变量）。

