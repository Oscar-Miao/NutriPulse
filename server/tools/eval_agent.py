"""Quantitative evaluation benchmark for NutriPulse Multi-Agent & Elastic Rules (Report Ch 11 & 16.6).

Runs reproducible synthetic scenarios in an isolated temporary SQLite database (zero production
mutation, zero LLM cost by default). Pass `--live` to additionally benchmark 2 real OpenAI-compatible
calls (cold vs SQLite cache hit; estimated cost < 0.01 RMB on DeepSeek).
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_ROOT.parent
sys.path.insert(0, str(SERVER_ROOT))


def _setup_user():
    from app.application.profile.service import (
        add_measurement,
        get_profile,
        preview_goal,
        set_goal,
        update_profile,
    )
    from app.infrastructure.db.database import migrate, transaction
    from app.infrastructure.db.seed import seed
    from app.shared.util import USER_ID, utc_now

    migrate()
    seed()
    with transaction() as db:
        db.execute(
            "UPDATE profiles SET birth_date='1998-05-01', target_eligibility='eligible', "
            "target_eligibility_checked_at=? WHERE user_id=?",
            (utc_now(), USER_ID),
        )
    update_profile(
        {
            "version": get_profile()["profile"]["version"],
            "display_name": "评测用户",
            "birth_date": "1998-05-01",
            "formula_sex": "male",
            "height_cm": 178,
            "activity_level": "light",
        }
    )
    add_measurement({"version": get_profile()["measurements_version"], "weight_kg": 72.0})
    set_goal(
        {
            "goal_type": "fat_loss",
            "preview_fingerprint": preview_goal({"goal_type": "fat_loss"})["input_fingerprint"],
        }
    )


def eval_decision_rules() -> dict:
    from app.agent.memory import MemoryManager
    from app.application.agent.decision_card import DecisionCardService
    from app.application.analytics.service import day_summary
    from app.application.fitness import service as fitness
    from app.application.nutrition.service import create_meal
    from app.infrastructure.db.database import transaction
    from app.shared.util import new_id, today

    scenarios = [
        ("R1_budget_overflow", "R1"),
        ("R2_strength_protein_gap", "R2"),
        ("R3_seven_day_repeat", "R3"),
        ("R4_fatigued_knee_rainy_reschedule", "R4"),
        ("R5_inactive_micro_activation", "R5"),
        ("NEG_normal_day_no_card", None),
    ]
    results = []
    latencies = []

    for name, expected_rule in scenarios:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["NUTRIPULSE_DB"] = str(Path(tmp) / f"{name}.sqlite3")
            os.environ["NUTRIPULSE_WEATHER_DISABLED"] = "1"
            os.environ["NUTRIPULSE_AGENT_URL"] = ""
            os.environ["NUTRIPULSE_LLM_API_KEY"] = ""
            _setup_user()
            mem = MemoryManager()
            svc = DecisionCardService(memory_manager=mem)

            if name == "R1_budget_overflow":
                target_kcal = float(day_summary(today())["target"]["kcal"])
                create_meal(
                    {
                        "local_date": today(),
                        "meal_type": "lunch",
                        "status": "CONSUMED",
                        "items": [{"display_name": "大餐", "amount": 100, "unit": "g", "kcal": round(target_kcal - 100, 1)}],
                    }
                )
                create_meal(
                    {
                        "local_date": today(),
                        "meal_type": "dinner",
                        "status": "PLANNED",
                        "note": "计划晚餐 ×1",
                        "items": [{"display_name": "鸡胸肉沙拉", "amount": 200, "unit": "g", "kcal": 420}],
                    }
                )
            elif name == "R2_strength_protein_gap":
                fitness.create_workout(
                    {
                        "version": fitness.workout_context()["version"],
                        "local_date": today(),
                        "workout_type": "strength",
                        "intensity": "moderate",
                        "minutes": 45,
                        "sets": [{"exercise_name": "卧推", "weight_kg": 40, "reps": 8}],
                    },
                    "eval-r2-workout",
                )
            elif name == "R3_seven_day_repeat":
                for offset in (1, 2, 3):
                    d = (date.fromisoformat(today()) - timedelta(days=offset)).isoformat()
                    sid, iid = new_id(), new_id()
                    with transaction() as db:
                        db.execute(
                            """INSERT INTO recommendation_sessions(id,user_id,local_date,meal_type,
                               context_snapshot_json,constraint_version,status) VALUES (?,?,?,?,?,?,'ACCEPTED')""",
                            (sid, "local-user", d, "dinner", "{}", "rules-v1"),
                        )
                        db.execute(
                            """INSERT INTO recommendation_items(id,session_id,candidate_type,candidate_ref_id,
                               title,nutrition_json,score,reason_json,modification_json,rank)
                               VALUES (?,?,?,?,?,?,?,?,?,?)""",
                            (iid, sid, "recipe", "r1", "测试菜", "{}", 1.0, "[]", "[]", 1),
                        )
                    create_meal(
                        {
                            "local_date": d,
                            "meal_type": "dinner",
                            "status": "CONSUMED",
                            "source_type": "recommendation",
                            "source_ref_id": iid,
                            "items": [{"display_name": "测试菜", "amount": 100, "unit": "g", "kcal": 300}],
                        }
                    )
                sid, iid = new_id(), new_id()
                with transaction() as db:
                    db.execute(
                        """INSERT INTO recommendation_sessions(id,user_id,local_date,meal_type,
                           context_snapshot_json,constraint_version,status) VALUES (?,?,?,?,?,?,'ACCEPTED')""",
                        (sid, "local-user", today(), "dinner", "{}", "rules-v1"),
                    )
                    db.execute(
                        """INSERT INTO recommendation_items(id,session_id,candidate_type,candidate_ref_id,
                           title,nutrition_json,score,reason_json,modification_json,rank)
                           VALUES (?,?,?,?,?,?,?,?,?,?)""",
                        (iid, sid, "recipe", "r1", "测试菜", "{}", 1.0, "[]", "[]", 1),
                    )
                create_meal(
                    {
                        "local_date": today(),
                        "meal_type": "dinner",
                        "status": "PLANNED",
                        "source_type": "recommendation",
                        "source_ref_id": iid,
                        "items": [{"display_name": "测试菜", "amount": 100, "unit": "g", "kcal": 300}],
                    }
                )
            elif name == "R4_fatigued_knee_rainy_reschedule":
                plans = fitness.list_plans()
                fitness.enroll(plans[0]["id"], today())
                mem.submit_checkin(
                    {
                        "energy_level": 1,
                        "tags": ["熬夜", "膝盖不适"],
                        "weather": {"city": "深圳", "temperature_c": 20.0, "weather_code": 63, "condition": "中雨", "is_rainy": True},
                    }
                )
            elif name == "R5_inactive_micro_activation":
                old_day = (date.fromisoformat(today()) - timedelta(days=3)).isoformat()
                fitness.create_workout(
                    {
                        "version": fitness.workout_context()["version"],
                        "local_date": old_day,
                        "workout_type": "running",
                        "intensity": "moderate",
                        "minutes": 30,
                        "kcal": 240,
                    },
                    "eval-r5-old",
                )

            t0 = time.perf_counter()
            card = svc.today_card("page_open")
            dt_ms = round((time.perf_counter() - t0) * 1000, 2)
            latencies.append(dt_ms)

            actual_rule = card["rule_id"] if card else None
            matched = actual_rule == expected_rule
            verified_ok = True
            if card is not None:
                accepted = svc.accept(card["id"])
                verified_ok = bool(accepted["status"] == "ACCEPTED" and accepted["verification"]["ok"])

            results.append(
                {
                    "scenario": name,
                    "expected": expected_rule,
                    "actual": actual_rule,
                    "matched": matched,
                    "verify_ok": verified_ok,
                    "latency_ms": dt_ms,
                }
            )

    passed = sum(1 for r in results if r["matched"] and r["verify_ok"])
    return {
        "total": len(results),
        "passed": passed,
        "accuracy": round(passed / len(results), 4),
        "p50_ms": round(statistics.median(latencies), 2),
        "p95_ms": round(sorted(latencies)[min(len(latencies) - 1, int(len(latencies) * 0.95))], 2),
        "details": results,
    }


def eval_multi_agent_critic() -> dict:
    from app.agent.memory import MemoryManager
    from app.agent.orchestrator import AgentOrchestrator
    from app.application.analytics.service import day_summary
    from app.application.profile.service import get_profile
    from app.application.recommendation.chat import _safe_recipes
    from app.infrastructure.agent.provider import ModelProvider
    from app.shared.util import today

    class _Stub(ModelProvider):
        def __init__(self, seq):
            self.seq = list(seq)

        def configured(self) -> bool:
            return True

        def model_name(self, agent_type: str) -> str:
            return "stub-adversarial"

        def invoke(self, agent_type: str, payload: dict, timeout: int = 45, *, operation=None) -> dict:
            return self.seq.pop(0)

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["NUTRIPULSE_DB"] = str(Path(tmp) / "critic_eval.sqlite3")
        os.environ["NUTRIPULSE_WEATHER_DISABLED"] = "1"
        _setup_user()
        state = get_profile()
        budget = day_summary(today())
        safe = _safe_recipes(state, budget)
        rids = list(safe.keys())
        bad_id, good_id = rids[0], rids[1]
        bad_name = safe[bad_id]["recipe"]["name"]
        mem = MemoryManager()
        ctx = mem.build_context(today(), state, budget)
        remaining = float(budget["energy"]["remaining_kcal"])

        cases = [
            (
                "clean_round1_pass",
                [{"reply": "推荐健康晚餐", "proposal": {"meal_type": "dinner", "recipe_id": good_id}}],
                "晚上想吃清淡点",
                1,
                False,
            ),
            (
                "dislike_intercept_and_recover_round2",
                [
                    {"reply": f"试试{bad_name}", "proposal": {"meal_type": "dinner", "recipe_id": bad_id}},
                    {"reply": "已替换", "proposal": {"meal_type": "dinner", "recipe_id": good_id}},
                ],
                f"晚上不吃{bad_name[:2]}",
                2,
                False,
            ),
            (
                "hallucinated_recipe_id_intercept_round2",
                [
                    {"reply": "虚构菜谱", "proposal": {"meal_type": "dinner", "recipe_id": "FAKE-999"}},
                    {"reply": "改用安全菜谱", "proposal": {"meal_type": "dinner", "recipe_id": good_id}},
                ],
                "晚上预算 800 千卡",
                2,
                False,
            ),
            (
                "triple_violation_degrades_safely_to_rules",
                [
                    {"reply": "b1", "proposal": {"meal_type": "dinner", "recipe_id": "FAKE-1"}},
                    {"reply": "b2", "proposal": {"meal_type": "dinner", "recipe_id": "FAKE-2"}},
                    {"reply": "b3", "proposal": {"meal_type": "dinner", "recipe_id": "FAKE-3"}},
                ],
                "晚上吃什么",
                3,
                True,
            ),
        ]

        details = []
        intercepted = 0
        total_adversarial = 3
        for idx, (label, seq, prompt, exp_rounds, exp_degraded) in enumerate(cases):
            orch = AgentOrchestrator(memory_manager=mem, provider=_Stub(seq))
            t0 = time.perf_counter()
            out = orch.run_meal_chat(
                chat_id=f"eval-chat-{idx}",
                user_content=prompt,
                history=[],
                chat_context={},
                safe_recipes=safe,
                agent_context=ctx,
                remaining_kcal=remaining,
            )
            dt_ms = round((time.perf_counter() - t0) * 1000, 2)
            trace = out["trace"]
            safe_out = out["proposal"] is None or out["proposal"]["recipe_id"] in safe
            has_intercept = any(s.get("agent") == "SafetyCriticAgent" and s.get("passed") is False for s in trace["steps"])
            if has_intercept:
                intercepted += 1
            ok = safe_out and trace["rounds"] == exp_rounds and (bool(trace["degraded_reason"]) == exp_degraded)
            details.append(
                {
                    "case": label,
                    "rounds": trace["rounds"],
                    "degraded": bool(trace["degraded_reason"]),
                    "safe_output": safe_out,
                    "ok": ok,
                    "latency_ms": dt_ms,
                }
            )

    return {
        "total": len(details),
        "passed": sum(1 for d in details if d["ok"]),
        "adversarial_interception_rate": round(intercepted / total_adversarial, 4),
        "safe_output_rate": round(sum(1 for d in details if d["safe_output"]) / len(details), 4),
        "details": details,
    }


def eval_live_cache() -> dict | None:
    from app.config import load_dotenv

    for key in ("NUTRIPULSE_LLM_API_KEY", "NUTRIPULSE_LLM_BASE_URL", "NUTRIPULSE_LLM_MODEL"):
        if not os.environ.get(key):
            os.environ.pop(key, None)
    load_dotenv(REPO_ROOT / ".env")
    if not os.environ.get("NUTRIPULSE_LLM_API_KEY"):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["NUTRIPULSE_DB"] = str(Path(tmp) / "live_cache.sqlite3")
        os.environ["NUTRIPULSE_AGENT_URL"] = ""
        _setup_user()
        from app.infrastructure.db.database import transaction
        from app.infrastructure.llm import build_default_provider
        from app.shared.util import USER_ID

        with transaction() as db:
            db.execute("UPDATE privacy_settings SET agent_sharing_enabled=1 WHERE user_id=?", (USER_ID,))
        provider = build_default_provider(use_cache=True)
        payload = {
            "rule_id": "R4",
            "title": "今天熬夜且膝盖不适，建议顺延高强度训练并改做 10 分钟恢复",
            "reason": "状态不佳时保住恢复度就是赢。",
        }
        t0 = time.perf_counter()
        out1 = provider.invoke("decision_card_polish", payload)
        cold_ms = round((time.perf_counter() - t0) * 1000, 1)
        t1 = time.perf_counter()
        out2 = provider.invoke("decision_card_polish", payload)
        warm_ms = round((time.perf_counter() - t1) * 1000, 1)
        speedup = round(cold_ms / max(warm_ms, 0.1), 1)
        return {
            "model": os.environ.get("NUTRIPULSE_LLM_MODEL"),
            "cold_ms": cold_ms,
            "warm_ms": warm_ms,
            "speedup_x": speedup,
            "cache_hit_on_second": bool(getattr(provider, "last_cache_hit", False)),
            "identical_output": out1 == out2,
            "sample_title": out1.get("title"),
        }


def write_markdown_report(summary: dict, out_path: Path) -> None:
    rules = summary["decision_rules"]
    critic = summary["multi_agent_critic"]
    live = summary.get("live_llm_cache")
    lines = [
        "# NutriPulse 智能体性能与安全评测报告（对应报告第 11 章 / 16.6 节）",
        "",
        f"生成时间：{summary['generated_at']}",
        "",
        "## 一、弹性决策规则闭环（R1–R5）准确率与耗时",
        "",
        f"- 覆盖场景数：**{rules['total']}**（含 R1 预算守卫、R2 蛋白缺口、R3 7天重复、R4 反断签弹性止损、R5 零摩擦微激活及阴性对照）",
        f"- 触发与回读验证通过率：**{rules['passed']}/{rules['total']} ({rules['accuracy']*100:.1f}%)**",
        f"- 决策延迟：**P50 = {rules['p50_ms']} ms，P95 = {rules['p95_ms']} ms**",
        "",
        "| 场景 | 期望规则 | 实际规则 | 触发匹配 | 执行回读验证 | 耗时 (ms) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for item in rules["details"]:
        lines.append(
            f"| `{item['scenario']}` | `{item['expected']}` | `{item['actual']}` | "
            f"{'PASS' if item['matched'] else 'FAIL'} | {'PASS' if item['verify_ok'] else 'FAIL'} | {item['latency_ms']} |"
        )

    lines.extend(
        [
            "",
            "## 二、三角色多智能体（Perception → Planner ↔ SafetyCritic）安全仲裁评测",
            "",
            f"- 场景通过率：**{critic['passed']}/{critic['total']}**",
            f"- 对抗/违规提案拦截率：**{critic['adversarial_interception_rate']*100:.1f}%**",
            f"- 最终输出安全合规率：**{critic['safe_output_rate']*100:.1f}%**",
            "",
            "| 测试用例 | 仲裁轮数 | 触发规则降级 | 输出安全 | 结果 | 耗时 (ms) |",
            "| :--- | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for item in critic["details"]:
        lines.append(
            f"| `{item['case']}` | {item['rounds']} | {'是' if item['degraded'] else '否'} | "
            f"{'是' if item['safe_output'] else '否'} | {'PASS' if item['ok'] else 'FAIL'} | {item['latency_ms']} |"
        )

    if live:
        lines.extend(
            [
                "",
                "## 三、真实大模型（OpenAI 兼容）+ SQLite 缓存装饰器加速实测",
                "",
                f"- 模型：`{live['model']}`",
                f"- 冷调用耗时：**{live['cold_ms']} ms**",
                f"- 缓存命中耗时：**{live['warm_ms']} ms**（加速比 **{live['speedup_x']}×**）",
                f"- 二次命中缓存：`{live['cache_hit_on_second']}`，结构化输出完全一致：`{live['identical_output']}`",
                f"- 真实润色示例：`{live['sample_title']}`",
            ]
        )

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Evaluate NutriPulse Agent accuracy, safety, and cache speedup.")
    parser.add_argument("--live", action="store_true", help="Run 1 live OpenAI-compatible cold/warm cache benchmark.")
    parser.add_argument("--write-doc", action="store_true", help="Write Markdown report to docs/智能体性能评测报告.md.")
    args = parser.parse_args()

    from app.shared.util import utc_now

    summary = {
        "generated_at": utc_now(),
        "decision_rules": eval_decision_rules(),
        "multi_agent_critic": eval_multi_agent_critic(),
        "live_llm_cache": eval_live_cache() if args.live else None,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.write_doc:
        out_path = REPO_ROOT / "docs" / "智能体性能评测报告.md"
        write_markdown_report(summary, out_path)
        print(f"Wrote {out_path}")


if __name__ == "__main__":
    main()
