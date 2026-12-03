# 配置对账工具（config-reconcile-demo）

从**目标状态（含批量修订历史）**、**主机采样（可能局部失败/整主机失败）**、
**带期限的临时维护例外**三类证据出发，逐台主机判断是否需要动作并给出依据；
再用**有状态的变更回放**对比“整组无条件纠正”与“按证据处理”两种策略，
以不变量校验证明按证据方案不会误覆盖仍有效的维护例外。

纯 Python 标准库实现（Python 3.11），无需安装任何依赖。

## 快速开始

```bash
# 一键：生成确定性本地样本 → 对账 → 两种策略计划 → 变更回放 → 中文报告 → 单元验收
./run_demo.sh

# 或分步
python3 -m reconcile.cli all                 # 生成样本（缺失时自动）并运行全流程
python3 -m reconcile.cli generate             # 只生成样本到 data/sample/
python3 -m reconcile.cli run                  # 只用已有样本重新分析
python3 -m unittest discover -s tests -v      # 20 项端到端/边界/确定性测试
```

默认读取 `data/sample/`，产物写入 `out/`。可用 `--data-dir/--out-dir/--as-of/--seed` 覆盖。

运行结束时 CLI 会打印每台主机的结论和 7 项验收检查；全部通过时退出码为 0。

## 任务要求与实现对照

| 要求 | 实现 |
|---|---|
| 从目标状态、主机采样、临时例外判断偏离 | `reconcile/reconcile.py`：折叠 `target_state.json` 的修订，逐键比较 `samples.json`，匹配 `exceptions.json` 时间窗 |
| 部分主机有维护例外且带期限 | 8 条例外：有效 4（含即将到期 1、授权值冲突 1）、未生效 1、已到期 3 |
| 采集缺失不能当配置已恢复 | 缺失键状态为 `unknown` 并生成 `recollect`；昨日采样仅作 `last_known_drift` 线索；`cache-01/02/03` 三主机覆盖该原则 |
| 生成带局部采集失败、例外到期、批量修订的本地样本 | `reconcile/generate.py` 确定性生成 16 台主机场景，种子 `20261204` |
| 比较整组纠正与按证据处理 | `reconcile/strategies.py` + `reconcile/replay.py`；`out/strategy-comparison.md` |
| 输出每台主机是否需要动作及依据 | `out/report.md`（总表 + 16 台逐键依据明细）、`out/reconciliation-report.json` |
| 实际变更回放检查没有误覆盖有效例外 | 回放器逐条应用变更并写事件流；`out/replay-check.json`、`out/replay/<strategy>/events.jsonl`；测试断言证据方案 0 违规、整组方案命中 4 条例外 |

## 样本场景矩阵（as-of = 2026-12-04T09:00:00Z）

| 主机 | 采样 | 场景 | 判定 | 需要动作 |
|---|---|---|---|---|
| web-01 | ok | 全量合规 | 合规 | 否 |
| web-02 | ok | `nginx.worker_connections` 512（目标 1024），无例外 | 未授权偏离 | 是：set |
| web-03 | ok | 例外 EX-MAINT-071 授权 worker 进程数=`1`（至 12-10） | 有效例外保护 | 否 |
| web-04 | ok | 日志 debug 例外 EX-MAINT-058 已于 11-27 到期，仍 debug | 例外到期仍漂移 | 是：set |
| db-01 | ok | 例外 EX-MAINT-074 授权 TLSv1.2，**12-05 12:00 到期（约 27h）** | 有效例外保护 + 到期跟踪 | 否（咨询） |
| db-02 | ok | root SSH 例外 EX-MAINT-066 已到期，仍 `yes` | 例外到期仍漂移 | 是：set |
| db-03 | ok | 有效例外 EX-MAINT-075 授权 TLSv1.2，实测 TLSv1.0 | 授权值冲突 | 是：人工复核（不自动写） |
| cache-01 | partial | `agent.version` 采集超时缺失（昨日 2.3.0 即旧漂移）；另有 logging=`debug` | 局部缺失 + 确认偏离 | 是：set logging + 补采 agent |
| cache-02 | failed | 整主机不可达；昨日证据显示 ip_forward=1、密码认证=yes | 整主机采集失败 | 是：全主机补采 |
| cache-03 | partial | 仅 `logging.level` 缺失；真值本为 info | 采集缺失待验证 | 是：补采 |
| mq-01 | ok | 批量修订后 agent 目标 2.4.1，仍 2.4.0 | 批量修订漂移 | 是：set |
| mq-02 | ok | 同样停在 2.4.0，但 EX-MAINT-079 授权冻结 2.4.0（至 12-12） | 有效例外保护（批量修订不覆盖例外） | 否 |
| api-01 | ok | 合规 | 合规 | 否 |
| lb-01 | ok | EX-MAINT-080 要到 12-10 才生效；当前连接数 2048 | 例外未生效即漂移 | 是：set |
| worker-01 | ok | 两项无例外偏离（root 登录 + 连接数） | 未授权偏离 | 是：2×set |
| worker-02 | ok | 到期例外 EX-MAINT-055 对应的 ip_forward 已恢复 0 | 合规（例外记录仍在） | 否 |

另含时间推进校验：以 `2026-12-05T13:00:00Z` 重跑引擎，db-01 立即翻转为
`DRIFT_EXCEPTION_EXPIRED` 并产生 TLS 纠正动作（见报告第 5 节）。

## 判定规则

对每个 `主机 × 配置键`：

1. **折叠目标修订**：按 `effective_at` 升序应用所有 `<= as_of` 的修订
   （基线修订给全量值，批量修订只覆盖变更键）。
2. **证据存在性**：键不在当前采样 `config` 中（或主机 `status=failed`）→
   `unknown`：生成 `recollect`；`prior_sample` 中的值只作为线索，
   若历史即偏离则标记 `last_known_drift=true`。**绝不判合规。**
3. **值一致** → `compliant`（即使存在例外记录）。
4. **值不一致 + 有效例外**（窗口 `[valid_from, expires_at)`）：
   - 实测值等于例外 `granted` 授权值，或例外为键级覆盖 → `authorized_drift`，不动作；
   - 实测值与 `granted` 冲突 → `exception_grant_mismatch`，生成 `review_exception`，
     自动计划不得写该键。
5. **值不一致 + 无有效例外**：
   - 仅有已到期记录 → `DRIFT_EXCEPTION_EXPIRED`；
   - 仅有未生效记录 → `DRIFT_EXCEPTION_NOT_YET_ACTIVE`；
   - 无记录 → `DRIFT_NO_EXCEPTION`；
   均生成 `set_config` 到当前目标。
6. 有效例外在 48 小时内到期 → 追加 `watch_exception` 咨询项（不是当前纠正动作）。

主机级 `needs_action` = 存在 `set_config` / `recollect` / `review_exception` 任一动作。

## 两种策略与回放校验

- **整组纠正 `group_enforce`**：16×8=128 条无条件 `set`，不读例外、不看采样完整度。
- **按证据处理 `evidence_driven`**：第一波 8 条有证据 set + 3 条聚合补采 + 1 条人工复核；
  回放器用 `ground_truth.json`（仿真真值，对账引擎不读取）模拟补采结果，
  成功则用刷新样本二次对账，产生第二波 1 条 set（cache-01 的 agent.version 2.3.0→2.4.1）；
  最后对回放后状态做全量复验并再次对账。

回放器把每条操作应用到状态副本，记录 `before/after/changed`、命中的有效例外、
是否改写授权值、是否在无采样证据下写入，输出 JSONL 事件流与最终状态。

**回放结论（本批样本）：**

| 不变量 | 整组纠正 | 按证据处理 |
|---|---|---|
| 触及有效例外保护键的写入 | ❌ 4 处（EX-MAINT-071/074/075/079） | ✅ 0 |
| 改写例外授权值 | ❌ 3 条（web-03/db-01/mq-02；db-03 为冲突键被强写） | ✅ 0 |
| 保护键初始→最终状态变化 | — | ✅ 0 |
| 对采样缺失键盲写 | 10 个操作（3 个改变值） | 0 |
| 回放复验后残余需动作主机 | 0（目标全符合，但例外被破坏） | 2（cache-02 采集未恢复、db-03 待人工裁决） |

整组策略的“100% 目标符合”正是反面教材：它把维护窗口内的授权值全部刷成目标值，
使例外记录与主机实际状态背离。验收测试同时断言整组方案**必须**被检出 ≥4 起违规
（负面对照，保证校验本身有牙齿），而证据方案违规数必须为 0。

## 目录结构

```
reconcile/
  model.py        时间/JSON/值比较工具
  generate.py     确定性样本生成（场景矩阵、修订、例外、真值）
  reconcile.py    对账引擎（修订折叠、逐键判定、主机分类、时间推进）
  strategies.py   整组纠正 / 按证据处理计划
  replay.py       有状态回放、补采闭环、不变量校验
  report.py       中文 Markdown 与 JSON/JSONL 产物
  pipeline.py     编排 + 场景预期自检 + 顶层验收检查
  cli.py          命令行
tests/
  test_pipeline.py  20 项测试（端到端断言 + 边界 + 确定性）
data/sample/      生成的本地样本（证据文件 + 仿真真值 + manifest）
out/
  report.md                    主报告：逐主机动作与依据
  strategy-comparison.md       两策略对比与回放明细
  reconciliation-report.json   机读逐主机判定
  strategy-comparison.json     机读对比指标
  replay-check.json            不变量与验收结论
  plans.json                   两种完整变更计划
  run-result.json              完整运行结果
  replay/group|evidence/
    events.jsonl               逐条变更事件（before/after/保护标记）
    final-state.json           回放后主机状态
    invariants.json            违规与不变量明细
run_demo.sh       一键跑流程 + 测试
```

## 接入你自己的数据

替换 `data/sample/` 下四个证据文件即可（`ground_truth.json` 仅回放/补采模拟需要，
真实使用时可把 `replay` 部分当作演练沙箱）：

- `target_state.json`：`key_catalog`（键名/类型/描述）+ `revisions`
  （`revision_id/effective_at/kind/changes`，按时间折叠）。
- `exceptions.json`：`exceptions[]`，每条含 `host_id/keys/granted/valid_from/expires_at`。
  窗口为半开区间 `[valid_from, expires_at)`。
- `samples.json`：`hosts[]`，每台含 `status(ok|partial|failed)`、`collected_at`、
  `config`（只放采到的键）、`missing_keys`、`collection_errors`，可选 `prior_sample`。
- `inventory.json`：主机清单（host_id/role/owner/zone 等，仅用于报告展示）。

时间均使用 ISO-8601（`Z` 结尾表示 UTC）。判定为纯函数式逻辑，可直接把
`reconcile.reconcile_bundle` / `run_pipeline` 嵌入既有编排。
