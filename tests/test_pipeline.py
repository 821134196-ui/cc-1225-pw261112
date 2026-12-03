"""端到端验收测试：

- 16 个编排场景的预期判定全部命中；
- 采集缺失/失败绝不被判合规，且聚合为补采动作；
- 有效例外保护的键不进入证据计划、回放零改动、授权值保持；
- 整组纠正负面对照确实误覆盖 4 条有效例外（证明回放校验有牙齿）；
- 补采闭环抓到 cache-01 缺失键背后的旧漂移并在第二波修复；
- 例外到期时间推进导致 db-01 判定翻转；
- 样本生成确定性；回放产物（JSONL/JSON/MD）齐备。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reconcile.generate import generate_sample  # noqa: E402
from reconcile.pipeline import run_pipeline  # noqa: E402
from reconcile.reconcile import exception_window_state  # noqa: E402


class PipelineEndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.data_dir = cls.tmp / "sample"
        cls.out_dir = cls.tmp / "out"
        cls.result = run_pipeline(
            data_dir=cls.data_dir,
            out_dir=cls.out_dir,
            generate_first=True,
        )
        cls.r = cls.result
        cls.decisions = {d["host_id"]: d for d in cls.r["decisions"]}
        cls.cmp = cls.r["comparison"]

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    # ---------- 总体 ----------
    def test_01_all_acceptance_checks_pass(self) -> None:
        failed = [c for c in self.r["checks"] if not c["passed"]]
        self.assertEqual(failed, [], msg=json.dumps(failed, ensure_ascii=False, indent=2))
        self.assertTrue(self.r["all_checks_passed"])
        self.assertEqual(len(self.r["decisions"]), 16)
        self.assertEqual(self.r["stats"]["hosts_needing_action"], 10)
        self.assertEqual(self.r["stats"]["hosts_no_action"], 6)

    def test_02_scenario_expectations_all_match(self) -> None:
        bad = [c for c in self.r["expectation_checks"] if not c["passed"]]
        self.assertEqual(bad, [], msg=json.dumps(bad, ensure_ascii=False, indent=2))

    # ---------- 逐主机判定 ----------
    def test_03_compliant_hosts(self) -> None:
        for host in ("web-01", "api-01", "worker-02"):
            d = self.decisions[host]
            self.assertFalse(d["needs_action"], msg=host)
            self.assertEqual(d["classification"], "compliant", msg=host)

    def test_04_active_exception_hosts_protected(self) -> None:
        expected = {
            "web-03": ("nginx.worker_processes", "1", "EX-MAINT-071"),
            "db-01": ("tls.min_version", "TLSv1.2", "EX-MAINT-074"),
            "mq-02": ("agent.version", "2.4.0", "EX-MAINT-079"),
        }
        for host, (key, granted, exc_id) in expected.items():
            d = self.decisions[host]
            self.assertFalse(d["needs_action"], f"{host} 不应需要纠正动作")
            kr = next(k for k in d["key_results"] if k["key"] == key)
            self.assertEqual(kr["state"], "authorized_drift")
            self.assertEqual(kr["exception"]["exception_id"], exc_id)
            self.assertEqual(kr["observed"], granted)
            # 证据计划中不得出现该主机该键的写操作
            writes = [
                op for op in self.r["plans"]["evidence"]["operations"]
                if op["type"] == "set_config" and op["host_id"] == host and op["key"] == key
            ]
            self.assertEqual(writes, [], f"{host}.{key} 被证据计划写入")

    def test_05_db01_expiring_soon_advisory(self) -> None:
        d = self.decisions["db-01"]
        self.assertTrue(any(a["exception_id"] == "EX-MAINT-074" for a in d["advisories"]))
        adv = next(a for a in d["advisories"] if a["exception_id"] == "EX-MAINT-074")
        self.assertLessEqual(adv["hours_remaining"], 48)
        self.assertGreater(adv["hours_remaining"], 0)

    def test_06_db03_grant_conflict_goes_manual_review(self) -> None:
        d = self.decisions["db-03"]
        self.assertTrue(d["needs_action"])
        reviews = [a for a in d["corrective_actions"] if a["type"] == "review_exception"]
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["key"], "tls.min_version")
        self.assertEqual(reviews[0]["exception_id"], "EX-MAINT-075")
        sets = [a for a in d["corrective_actions"] if a["type"] == "set_config"]
        self.assertEqual(sets, [])
        kr = next(k for k in d["key_results"] if k["key"] == "tls.min_version")
        self.assertEqual(kr["state"], "exception_grant_mismatch")

    def test_07_expired_exception_drift_remediated(self) -> None:
        cases = {
            "web-04": ("logging.level", "EX-MAINT-058"),
            "db-02": ("ssh.permit_root_login", "EX-MAINT-066"),
        }
        for host, (key, exc_id) in cases.items():
            d = self.decisions[host]
            self.assertTrue(d["needs_action"], host)
            set_acts = [a for a in d["corrective_actions"] if a["type"] == "set_config"]
            self.assertEqual(len(set_acts), 1)
            self.assertEqual(set_acts[0]["key"], key)
            self.assertEqual(set_acts[0]["reason_code"], "DRIFT_EXCEPTION_EXPIRED")
            self.assertEqual(set_acts[0]["exception_id"], exc_id)

    def test_08_pending_exception_does_not_protect(self) -> None:
        d = self.decisions["lb-01"]
        self.assertEqual(d["classification"], "pending_exception_drift")
        set_acts = [a for a in d["corrective_actions"] if a["type"] == "set_config"]
        self.assertEqual([a["key"] for a in set_acts], ["nginx.worker_connections"])

    def test_09_partial_and_failed_collection_not_recovered(self) -> None:
        # cache-01：单键缺失 + 另有确认偏离
        c1 = self.decisions["cache-01"]
        self.assertTrue(c1["needs_action"])
        unknown = [k for k in c1["key_results"] if k["state"] == "unknown"]
        self.assertEqual([k["key"] for k in unknown], ["agent.version"])
        self.assertTrue(unknown[0]["last_known_drift"])  # 昨日 2.3.0 即偏离
        recollect = [a for a in c1["corrective_actions"] if a["type"] == "recollect"]
        self.assertEqual(len(recollect), 1)
        self.assertEqual(recollect[0]["keys"], ["agent.version"])
        sets = [a["key"] for a in c1["corrective_actions"] if a["type"] == "set_config"]
        self.assertEqual(sets, ["logging.level"])

        # cache-02：整主机失败，一条聚合补采覆盖 8 键，无任何 set
        c2 = self.decisions["cache-02"]
        self.assertEqual(c2["classification"], "collection_failed")
        recollect2 = [a for a in c2["corrective_actions"] if a["type"] == "recollect"]
        self.assertEqual(len(recollect2), 1)
        self.assertEqual(len(recollect2[0]["keys"]), 8)
        self.assertEqual([a for a in c2["corrective_actions"] if a["type"] == "set_config"], [])
        self.assertTrue(all(k["state"] == "unknown" for k in c2["key_results"]))

        # cache-03：真值合规但证据缺失，仍须补采
        c3 = self.decisions["cache-03"]
        self.assertEqual(c3["classification"], "collection_gap")
        recollect3 = [a for a in c3["corrective_actions"] if a["type"] == "recollect"]
        self.assertEqual(recollect3[0]["keys"], ["logging.level"])
        self.assertEqual([a for a in c3["corrective_actions"] if a["type"] == "set_config"], [])

    def test_10_batch_revision_drift(self) -> None:
        mq1 = self.decisions["mq-01"]
        sets = [a for a in mq1["corrective_actions"] if a["type"] == "set_config"]
        self.assertEqual(len(sets), 1)
        self.assertEqual(sets[0]["key"], "agent.version")
        self.assertEqual(sets[0]["observed"], "2.4.0")
        self.assertEqual(sets[0]["target"], "2.4.1")
        self.assertEqual(sets[0]["evidence"][0]["revision_id"], "rev-batch-20261203-tls-agent")

    def test_11_multi_drift_host(self) -> None:
        w1 = self.decisions["worker-01"]
        keys = sorted(a["key"] for a in w1["corrective_actions"] if a["type"] == "set_config")
        self.assertEqual(keys, ["nginx.worker_connections", "ssh.permit_root_login"])

    # ---------- 计划与回放 ----------
    def test_12_plan_shapes(self) -> None:
        group = self.r["plans"]["group"]
        evidence = self.r["plans"]["evidence"]
        self.assertEqual(group["operation_count"], 16 * 8)
        self.assertEqual(len(group["operations"]), 128)
        type_counts = {}
        for op in evidence["operations"]:
            type_counts[op["type"]] = type_counts.get(op["type"], 0) + 1
        self.assertEqual(type_counts, {"set_config": 8, "recollect": 3, "review_exception": 1})

    def test_13_evidence_replay_zero_exception_violations(self) -> None:
        acc = self.cmp["acceptance"]
        self.assertTrue(acc["evidence_zero_exception_violations"])
        self.assertTrue(acc["evidence_grants_preserved"])
        inv = self.cmp["evidence"]["loop"]["invariants"]
        self.assertEqual(inv["evidence_plan_touches_active_exception_keys"], 0)
        self.assertEqual(inv["protected_key_changes_during_replay"], [])
        preservation = {(g["exception_id"], g["key"]): g["preserved"]
                        for g in inv["granted_value_preservation"]}
        self.assertTrue(all(preservation.values()))
        self.assertEqual(set(preservation), {
            ("EX-MAINT-071", "nginx.worker_processes"),
            ("EX-MAINT-074", "tls.min_version"),
            ("EX-MAINT-079", "agent.version"),
        })

    def test_14_group_replay_demonstrates_hazard(self) -> None:
        g = self.cmp["group"]
        self.assertGreaterEqual(g["replay_stats"]["violation_count"], 4)
        ids = {eid for v in g["violations"] for eid in v["exception_ids"]}
        self.assertEqual(ids, {"EX-MAINT-071", "EX-MAINT-074", "EX-MAINT-075", "EX-MAINT-079"})
        # 三条与授权值一致的例外被直接改写授权值；db-03 是实测已偏离授权的冲突键
        self.assertEqual(g["replay_stats"]["granted_value_overwrites"], 3)
        overwritten = {(v["host_id"], v["key"]) for v in g["violations"]}
        self.assertEqual(overwritten, {
            ("web-03", "nginx.worker_processes"),
            ("db-01", "tls.min_version"),
            ("db-03", "tls.min_version"),
            ("mq-02", "agent.version"),
        })
        # 整组策略对采集缺失键盲写
        self.assertEqual(g["ops_on_missing_keys"], 10)

    def test_15_evidence_loop_closes_collection_gap(self) -> None:
        inv = self.cmp["evidence"]["loop"]["invariants"]
        fixes = inv["wave2_newly_confirmed_fixes"]
        self.assertEqual(len(fixes), 1)
        self.assertEqual((fixes[0]["host_id"], fixes[0]["key"]), ("cache-01", "agent.version"))
        self.assertEqual(fixes[0]["before"], "2.3.0")
        self.assertEqual(fixes[0]["after"], "2.4.1")
        # 回放后残余仅为：采集仍失败的 cache-02、需人工裁决的 db-03
        residual = {r["host_id"] for r in inv["post_replay_residual_hosts"]}
        self.assertEqual(residual, {"cache-02", "db-03"})
        # cache-02 最终状态仍保留其原始真值偏差（证据策略从未盲写）
        final_state = self.cmp["evidence"]["loop"]["final_state"]
        self.assertEqual(final_state["cache-02"]["network.ip_forward"], 1)
        self.assertEqual(final_state["cache-02"]["ssh.password_authentication"], "yes")

    def test_16_group_post_replay_all_target_but_exceptions_broken(self) -> None:
        # 整组回放后目标符合率 100%（无残余），但 4 条例外被破坏——对比报告的核心论点
        self.assertEqual(self.cmp["group"]["post_residual"], [])
        final_state = self.cmp["group"]["replay"]["final_state"]
        self.assertEqual(final_state["web-03"]["nginx.worker_processes"], "auto")
        self.assertEqual(final_state["db-01"]["tls.min_version"], "TLSv1.3")
        self.assertEqual(final_state["mq-02"]["agent.version"], "2.4.1")

    def test_17_time_travel_expiry_flips_db01(self) -> None:
        tt = self.r["time_travel"]
        self.assertEqual(len(tt), 1)
        self.assertTrue(tt[0]["passed"])
        db01 = tt[0]["actual"][0]
        self.assertTrue(db01["needs_action"])
        self.assertTrue(any(
            x["type"] == "set_config" and x["reason_code"] == "DRIFT_EXCEPTION_EXPIRED"
            and x["key"] == "tls.min_version"
            for x in db01["actions"]
        ))

    def test_18_artifact_files_written(self) -> None:
        for rel in ("report.md", "strategy-comparison.md", "reconciliation-report.json",
                    "strategy-comparison.json", "plans.json", "replay-check.json",
                    "run-result.json",
                    "replay/group/events.jsonl", "replay/group/final-state.json",
                    "replay/group/invariants.json",
                    "replay/evidence/events.jsonl", "replay/evidence/final-state.json",
                    "replay/evidence/invariants.json"):
            p = self.out_dir / rel
            self.assertTrue(p.exists() and p.stat().st_size > 0, msg=rel)
        group_events = [json.loads(line) for line in
                        (self.out_dir / "replay/group/events.jsonl").read_text().splitlines()]
        self.assertEqual(len(group_events), 128)
        evidence_events = [json.loads(line) for line in
                          (self.out_dir / "replay/evidence/events.jsonl").read_text().splitlines()]
        # 第一波 12 事件 + 3 补采事件 + 第二波 1 事件 = 16
        self.assertEqual(len(evidence_events), 16)
        # 证据事件流中不存在“改动有效例外保护键”的 set 事件
        bad = [e for e in evidence_events
               if e.get("type") == "set_config" and e.get("touches_protected_key") and e.get("changed")]
        self.assertEqual(bad, [])
        md = (self.out_dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("每台主机是否需要动作", md)
        self.assertIn("EX-MAINT-074", md)


class GeneratorDeterminismTest(unittest.TestCase):
    def test_generate_is_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d1 = Path(tmp) / "a"
            d2 = Path(tmp) / "b"
            generate_sample(d1, seed=20261204)
            generate_sample(d2, seed=20261204)
            names = ["inventory.json", "target_state.json", "exceptions.json",
                     "samples.json", "ground_truth.json", "manifest.json"]
            for name in names:
                self.assertEqual(
                    (d1 / name).read_text(encoding="utf-8"),
                    (d2 / name).read_text(encoding="utf-8"),
                    msg=f"{name} 两次生成不一致",
                )

    def test_exception_window_boundaries(self) -> None:
        exc = {
            "valid_from": "2026-12-05T12:00:00Z",
            "expires_at": "2026-12-05T12:00:00Z",
        }  # 退化窗口仅为边界测试构造
        self.assertEqual(exception_window_state(exc, "2026-12-05T11:59:59Z"), "pending")
        exc2 = {"valid_from": "2026-12-01T00:00:00Z", "expires_at": "2026-12-05T12:00:00Z"}
        self.assertEqual(exception_window_state(exc2, "2026-12-05T12:00:00Z"), "expired")
        self.assertEqual(exception_window_state(exc2, "2026-12-05T11:59:59Z"), "active")
        self.assertEqual(exception_window_state(exc2, "2026-12-01T00:00:00Z"), "active")


if __name__ == "__main__":
    unittest.main(verbosity=2)
