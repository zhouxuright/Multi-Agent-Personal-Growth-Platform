"""接口冒烟测试：逐个调用全部 API，验证均返回 200。

用法（后端已启动）：
    .venv/Scripts/python.exe scripts/smoke_test.py
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime

import httpx

BASE = "http://127.0.0.1:8000"
today = date.today().isoformat()
results: list[tuple[str, str, int, str]] = []


def call(method: str, path: str, body: dict | None = None, note: str = "") -> dict | None:
    url = f"{BASE}{path}"
    try:
        resp = httpx.request(method, url, json=body, timeout=60.0)
        ok = resp.status_code == 200
        detail = ""
        data = None
        try:
            payload = resp.json()
            data = payload.get("data")
            detail = payload.get("message", "")
        except Exception:
            detail = resp.text[:80]
        results.append((method, path, resp.status_code, detail))
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {resp.status_code}  {method:6s} {path:42s} {note or detail}")
        return data
    except Exception as exc:  # noqa: BLE001
        results.append((method, path, 0, str(exc)))
        print(f"[FAIL] ERR   {method:6s} {path:42s} {exc}")
        return None


def main() -> int:
    print("=" * 78)
    print("LifeOS API 冒烟测试")
    print("=" * 78)

    # ---- 读接口 ----
    call("GET", "/")
    call("GET", "/api/health")
    call("GET", "/api/meta")
    call("GET", "/api/dashboard/overview")
    call("GET", "/api/agents")
    call("GET", "/api/agents/planner")
    call("GET", "/api/agents/planner/runs")
    call("GET", "/api/agents/planner/memories")
    call("GET", "/api/runs")
    call("GET", "/api/memories")
    call("GET", "/api/users/me")
    call("GET", "/api/goals")
    call("GET", "/api/tasks")
    call("GET", "/api/tasks?status=todo")
    call("GET", "/api/tasks/today")
    habits = call("GET", "/api/habits")
    call("GET", "/api/journals")
    call("GET", "/api/insights")
    call("GET", "/api/events")
    call("GET", "/api/events?type=task.completed")

    # ---- Agent 执行 ----
    for code in ("planner", "coach", "guardian", "banker", "reviewer"):
        call("POST", f"/api/agents/{code}/run", {"message": "给我今天的建议"}, note=f"执行 {code}")

    # ---- 多轮对话 ----
    first = call("POST", "/api/agents/planner/chat", {"message": "为什么是这个顺序？"}, note="首轮对话")
    conv_id = first["conversation_id"] if first else None
    if conv_id:
        call(
            "POST",
            "/api/agents/planner/chat",
            {"message": "那我下午只剩1小时怎么排？", "conversation_id": conv_id},
            note="续聊（带上下文）",
        )
        call("GET", "/api/conversations")
        call("GET", f"/api/conversations/{conv_id}")

    # ---- 全局意图路由 ----
    routed = call("POST", "/api/route", {"message": "我这周总是熬夜，怎么改？"}, note="全局指令分派")
    if routed:
        print(f"        → 分派给：{routed['agent_name']}（{routed['agent_role']}）· {routed['method']}")

    # ---- 自然语言解析 ----
    parsed = call("POST", "/api/tasks/parse", {"text": "明天下午三点前写完接口联调，P1"}, note="解析任务")
    if parsed:
        print(
            f"        → 解析结果：{parsed['title']} / {parsed['domain']}"
            f" / P{parsed['priority']} / {parsed['due_date']}"
        )

    # ---- 写接口：目标 ----
    goal = call(
        "POST",
        "/api/goals",
        {"title": "【测试】每周复盘一次", "domain": "mind", "description": "冒烟测试创建"},
    )
    goal_id = goal["id"] if goal else None
    if goal_id:
        call("GET", f"/api/goals/{goal_id}")
        call("PATCH", f"/api/goals/{goal_id}", {"progress": 50})

    # ---- 写接口：任务 ----
    task = call(
        "POST",
        "/api/tasks",
        {"title": "【测试】验证接口返回 200", "domain": "efficiency", "priority": 1, "goal_id": goal_id},
    )
    task_id = task["id"] if task else None
    if task_id:
        call("PATCH", f"/api/tasks/{task_id}", {"notes": "冒烟测试备注"})
        call("POST", f"/api/tasks/{task_id}/complete")
        call("POST", f"/api/tasks/{task_id}/complete", note="重复完成（幂等）")

    # ---- 写接口：习惯 ----
    habit = call("POST", "/api/habits", {"name": "【测试】喝一杯水", "domain": "health", "icon": "💧"})
    habit_id = habit["id"] if habit else None
    if habit_id:
        call("POST", f"/api/habits/{habit_id}/checkin")
        call("POST", f"/api/habits/{habit_id}/checkin", note="重复打卡（幂等）")
        call("GET", f"/api/habits/{habit_id}/logs")
    if habits:
        call("POST", f"/api/habits/{habits[0]['id']}/checkin", note="真实习惯打卡")

    # ---- 写接口：日志 ----
    journal = call(
        "POST",
        "/api/journals",
        {
            "title": "【测试】今天有点累",
            "content": "写了一天代码，有点累，但接口全通了。",
            "mood": 3,
            "energy": 2,
            "tags": "测试",
        },
    )
    journal_id = journal["id"] if journal else None
    if journal_id:
        call("GET", f"/api/journals/{journal_id}")

    # ---- 写接口：复盘 ----
    insight = call("POST", "/api/insights/generate", note="生成周报")
    insight_id = insight["id"] if insight else None
    if insight_id:
        call("GET", f"/api/insights/{insight_id}")

    # ---- P2：通知中心 ----
    notes = call("GET", "/api/notifications")
    call("GET", "/api/notifications?unread_only=true")
    call("GET", "/api/notifications/unread-count")
    call("POST", "/api/notifications/trigger?kind=daily_brief&force=true", note="主动推送简报")
    if notes:
        call("POST", f"/api/notifications/{notes[0]['id']}/read", note="标记已读")
    call("POST", "/api/notifications/read-all", note="全部已读")

    # ---- P2：Agent 圆桌 ----
    call("GET", "/api/debates")
    debate = call("POST", "/api/debates", {"topic": "今天先做联调还是先写文档？"}, note="四轮圆桌")
    debate_id = debate["id"] if debate else None
    if debate_id:
        call("GET", f"/api/debates/{debate_id}")

    # ---- P3：数据备份 ----
    call("GET", "/api/backup/summary")
    call("GET", "/api/backup/export", note="JSON 全量导出")
    call("GET", "/api/backup/markdown", note="Markdown 归档")

    # ---- P4：Agent 工具调用 ----
    call("GET", "/api/tools", note="工具目录")
    made = call(
        "POST",
        "/api/tools/create_task/run",
        {"args": {"title": "冒烟测试工具任务", "domain": "efficiency"}},
        note="手动执行工具",
    )
    made_id = ((made or {}).get("after") or {}).get("task_id")
    if made_id:
        call("DELETE", f"/api/tasks/{made_id}")
    call("POST", "/api/tools/list_tasks/run", {"args": {"status": "todo", "limit": 3}}, note="只读工具")
    acted = call(
        "POST",
        "/api/agents/planner/chat",
        {"message": "帮我建个任务：冒烟测试动作"},
        note="对话里触发工具",
    )
    acts = (acted or {}).get("actions") or []
    if acts and acts[0].get("run_id") is not None:
        call(
            "POST",
            f"/api/tools/undo/{acts[0]['run_id']}/{acts[0]['index']}",
            note="撤销动作",
        )

    # ---- P5：全局记忆 / 反馈采纳率 / Handoff ----
    call("GET", "/api/quality", note="全部 Agent 采纳率")
    call("GET", "/api/agents/planner/quality", note="单 Agent 采纳率")
    call("GET", "/api/memories?scope=global", note="只看全局约束")
    call("GET", "/api/memories?scope=agent&agent_code=planner")

    mem = call(
        "POST",
        "/api/memories",
        {"content": "冒烟测试：周三晚有课不要排任务", "scope": "global", "importance": 0.9},
        note="写入全局约束",
    )
    mem_id = (mem or {}).get("id")
    if mem_id:
        call("PATCH", f"/api/memories/{mem_id}", {"importance": 0.6, "scope": "agent"}, note="改记忆")

    reply_id = ((acted or {}).get("reply") or {}).get("id")
    if reply_id:
        rated = call(
            "POST",
            f"/api/messages/{reply_id}/feedback",
            {"value": -1, "note": "冒烟测试：太笼统了"},
            note="点踩并反写记忆",
        )
        call("POST", f"/api/messages/{reply_id}/feedback", {"value": 0}, note="取消评价")
        fix_id = (rated or {}).get("memory_id")
        if fix_id:
            call("DELETE", f"/api/memories/{fix_id}", note="清理纠错记忆")

    if mem_id:
        call("DELETE", f"/api/memories/{mem_id}", note="删除测试记忆")

    # 对话自动沉淀的「用户曾问：…」也一并清掉，避免冒烟污染记忆库
    for m in call("GET", "/api/memories?limit=200") or []:
        if "冒烟测试" in (m.get("content") or ""):
            call("DELETE", f"/api/memories/{m['id']}", note="清理冒烟记忆")

    handed = call(
        "POST",
        "/api/tools/handoff/run",
        {"args": {"target": "coach", "reason": "冒烟测试转交"}},
        note="转交给知微",
    )
    handoff_conv = ((handed or {}).get("after") or {}).get("conversation_id")
    if handoff_conv:
        call("DELETE", f"/api/conversations/{handoff_conv}", note="清理转交会话")

    # ---- P7：澄清候选 + 自定义自动化 ----
    call("POST", "/api/tools/checkin_habit/run", {"args": {}}, note="习惯候选（应返回 need_choice）")

    made = call(
        "POST",
        "/api/automations",
        {"text": "每周日晚上 8 点冒烟测试：复盘这周"},
        note="一句话建自动化规则",
    )
    rule_id = (made or {}).get("id")
    if rule_id:
        call("GET", "/api/automations", note="自动化列表")
        call("PATCH", f"/api/automations/{rule_id}", {"enabled": False}, note="暂停规则")
        call("PATCH", f"/api/automations/{rule_id}", {"enabled": True}, note="恢复规则")
        call("POST", f"/api/automations/{rule_id}/run", note="立即执行规则")

    # ---- 清理 ----
    if rule_id:
        call("DELETE", f"/api/automations/{rule_id}", note="删除规则")

    # ---- P8：计划 → 确认 → 批量执行 ----
    plan_task = call(
        "POST", "/api/tasks", {"title": "冒烟测试：计划对象", "priority": 2}, note="建计划对象"
    )
    plan_task_id = (plan_task or {}).get("id")
    if plan_task_id:
        # 直接调工具建计划：冒烟只验证接口链路，模型是否主动提计划由 verify_p8 负责
        drafted = call(
            "POST",
            "/api/tools/propose_plan/run",
            {
                "args": {
                    "title": "冒烟测试计划",
                    "summary": "冒烟用：改期 + 建任务",
                    "steps": [
                        {
                            "tool": "reschedule_task",
                            "args": {"task_id": plan_task_id, "due_date": "2026-12-01"},
                            "desc": "把冒烟测试任务挪到 12-01",
                        },
                        {
                            "tool": "create_task",
                            "args": {"title": "冒烟测试：计划副产物", "priority": 3},
                            "desc": "建一个副产物任务",
                        },
                    ],
                }
            },
            note="生成待确认计划",
        )
        plan_id = ((drafted or {}).get("after") or {}).get("plan_id") or 0
        if plan_id:
            call("GET", "/api/plans", note="计划列表")
            call("GET", f"/api/plans/{plan_id}", note="计划详情")
            call("POST", f"/api/plans/{plan_id}/execute", note="确认执行")
            call("POST", f"/api/plans/{plan_id}/undo", note="整体撤销")

    # 模型若自己又提了一份计划，一并取消掉
    for p in call("GET", "/api/plans?status=pending&limit=20") or []:
        call("POST", f"/api/plans/{p['id']}/cancel", note="清理待确认计划")

    # ---- P9：多 Agent 分工求解 ----
    call("GET", "/api/team/roster", note="团队花名册")
    call("GET", "/api/team/preview?question=%E8%AF%A5%E4%B8%8D%E8%AF%A5%E6%8A%A5%E8%AF%BE", note="选人预览")
    call(
        "POST",
        "/api/team/solve",
        {"question": "冒烟测试：时间紧又想学习，怎么安排", "agents": ["planner", "coach"]},
        note="团队会诊",
    )
    call("GET", "/api/team/runs?limit=3", note="会诊历史")

    # ---- P10：记忆体检（E）+ 目标反推（F）----
    health = call("GET", "/api/memories/health", note="记忆体检")
    noise_ids = [n["id"] for n in (health or {}).get("noise") or []][:2]
    if noise_ids:
        call(
            "POST",
            "/api/memories/health/resolve",
            {"action": "archive_noise", "drop_ids": noise_ids},
            note="归档噪声记忆",
        )
    dup = ((health or {}).get("duplicates") or [{}])[0]
    if dup.get("keep") and dup.get("drops"):
        call(
            "POST",
            "/api/memories/health/resolve",
            {
                "action": "keep",
                "keep_id": dup["keep"]["id"],
                "drop_ids": [d["id"] for d in dup["drops"]],
            },
            note="去重记忆",
        )
    call("POST", "/api/memories/cleanup", note="一键清理噪声")

    decomposed = call(
        "POST",
        "/api/goals/decompose",
        {"title": "冒烟测试：两个月内跑完 10 公里", "use_llm": False},
        note="目标反推（模板）",
    )
    goal_plan_id = (decomposed or {}).get("id") or 0
    if goal_plan_id:
        call("GET", f"/api/plans/{goal_plan_id}", note="反推计划详情")
        call("POST", f"/api/plans/{goal_plan_id}/execute", note="反推计划执行")
        call("POST", f"/api/plans/{goal_plan_id}/undo", note="反推计划撤销")

    # ---- P11：条件触发（G）+ 决策日志（H）----
    rules = call("GET", "/api/triggers", note="条件触发规则")
    call("GET", "/api/triggers/metrics", note="可用指标")
    call("GET", "/api/triggers/summary", note="触发规则总览")
    if rules:
        call("POST", f"/api/triggers/{rules[0]['id']}/test", note="规则试运行")
        call("PATCH", f"/api/triggers/{rules[0]['id']}", {"enabled": True}, note="规则开关")
    probe = call(
        "POST",
        "/api/triggers",
        {
            "name": "冒烟测试：逾期任务",
            "metric": "overdue_tasks",
            "op": ">=",
            "threshold": 0,
            "agent_code": "planner",
            "cooldown_hours": 24,
        },
        note="新建触发规则",
    )
    probe_id = (probe or {}).get("id") or 0
    if probe_id:
        call("POST", f"/api/triggers/{probe_id}/test", note="新规则试运行")
        call("POST", "/api/triggers/run?force=true&limit=2", note="立即检查全部规则")
        call("PATCH", f"/api/triggers/{probe_id}", {"threshold": 99}, note="改阈值")
        call("DELETE", f"/api/triggers/{probe_id}", note="删除触发规则")

    call("GET", "/api/decisions?limit=20", note="决策日志")
    call("GET", "/api/decisions/stats?days=30", note="决策采纳率")
    call("GET", "/api/decisions/quality?days=90", note="决策判断质量")
    call("GET", "/api/decisions/due?limit=10", note="待回看清单")
    call("GET", "/api/decisions/kinds", note="决策类型清单")
    call("GET", "/api/decisions?kind=sort&outcome=pending", note="决策过滤")
    latest = call("GET", "/api/decisions?limit=1") or []
    if latest:
        did = latest[0]["id"]
        call("GET", f"/api/decisions/{did}", note="决策详情")
        call("POST", f"/api/decisions/{did}/mark", {"outcome": "accepted", "note": "冒烟"}, note="标记采纳")
        call("POST", f"/api/decisions/{did}/mark", {"outcome": "pending"}, note="改回待评")
        # 回看写进去之后再撤销，冒烟跑完不会给质量统计留下假样本
        call("POST", f"/api/decisions/{did}/review", {"verdict": "mixed", "note": "冒烟"}, note="事后回看")
        call("POST", f"/api/decisions/{did}/review", {"verdict": "right", "note": "冒烟改判"}, note="回看改判")
        call("POST", f"/api/decisions/{did}/review", {"verdict": "", "note": ""}, note="撤销回看")

    # ---- 时间块排程 ----
    call("GET", "/api/blocks/day", note="日视图")
    call("GET", "/api/blocks", note="当天时间块")
    call("POST", "/api/blocks/auto-plan", {"slot_min": 30, "limit": 5}, note="自动排程")
    call("POST", "/api/blocks/clear-auto", note="清掉自动排程")
    block = call(
        "POST",
        "/api/blocks",
        {
            "title": "冒烟测试时间块",
            "start_at": f"{today}T06:00:00",
            "end_at": f"{today}T06:20:00",
            "kind": "routine",
        },
        note="手动排一块",
    )
    bid = (block or {}).get("id") or 0
    if bid:
        call("PATCH", f"/api/blocks/{bid}", {"note": "冒烟"}, note="改时间块")
        call("POST", f"/api/blocks/{bid}/done", note="标记时间块完成")
        call("DELETE", f"/api/blocks/{bid}", note="删除时间块")

    # ---- 批量粘贴录入 ----
    parsed = call(
        "POST",
        "/api/tasks/bulk-parse",
        {"text": "- 冒烟测试批量A #健康 P1 明天\n- 冒烟测试批量B 3天后"},
        note="批量解析",
    )
    items = [
        {
            "title": i["title"],
            "domain": i["domain"],
            "priority": i["priority"],
            "due_date": i["due_date"],
            "xp_reward": i["xp_reward"],
        }
        for i in (parsed or {}).get("items", [])
    ]
    bulk = call("POST", "/api/tasks/bulk", {"items": items}, note="批量导入")
    for t in (bulk or {}).get("tasks", []):
        call("DELETE", f"/api/tasks/{t['id']}", note="清理批量导入的任务")

    # ---- 记忆槽位覆盖 ----
    # 用带时间戳的内容，避免和真实记忆撞名被 remember 的去重逻辑复用
    stamp = datetime.now().strftime("%H%M%S")
    m_old = call(
        "POST",
        "/api/memories",
        {"content": f"我住在冒烟城A区{stamp}", "scope": "agent", "agent_code": "planner", "importance": 0.5},
        note="写入槽位记忆",
    )
    m_new = call(
        "POST",
        "/api/memories",
        {"content": f"我搬到冒烟城B区{stamp}", "scope": "agent", "agent_code": "planner", "importance": 0.5},
        note="覆盖同槽位记忆",
    )
    if (m_old or {}).get("id"):
        call("GET", f"/api/memories/{m_old['id']}/chain", note="记忆覆盖链")
    call("GET", "/api/memories/superseded", note="被取代的记忆")
    call("GET", "/api/memories?status=superseded", note="按状态筛选记忆")
    for m in (m_old, m_new):
        if m and m.get("id"):
            call("DELETE", f"/api/memories/{m['id']}", note="清理槽位记忆")

    # ---- 引用式回答 ----
    # 会话标题取消息前缀，后面统一按「冒烟测试」开头清理，这里不再单独删
    call(
        "POST",
        "/api/agents/planner/chat",
        {"message": "冒烟测试：结合我的记录说说接口联调"},
        note="带引用的对话",
    )

    # ---- 自我反思 ----
    call("GET", "/api/reflections/summary", note="反思汇总")
    call("GET", "/api/reflections", note="反思历史")
    refl = call(
        "POST",
        "/api/reflections/run",
        {"agent_code": "guardian", "window_days": 14, "use_llm": False},
        note="跑一次反思",
    )
    call("GET", "/api/reflections/active/guardian", note="当前生效经验")
    if (refl or {}).get("id"):
        call("POST", f"/api/reflections/{refl['id']}/rollback", note="回滚反思版本")

    # ---- 清理 ----
    for t in call("GET", "/api/tasks?limit=300") or []:
        if t["title"].startswith("冒烟测试"):
            call("DELETE", f"/api/tasks/{t['id']}", note="清理冒烟任务")
    for c in call("GET", "/api/conversations?limit=100") or []:
        if (c.get("title") or "").startswith(("把「冒烟测试", "冒烟测试")):
            call("DELETE", f"/api/conversations/{c['id']}", note="清理冒烟会话")

    if debate_id:
        call("DELETE", f"/api/debates/{debate_id}")
    if task_id:
        call("DELETE", f"/api/tasks/{task_id}")
    if habit_id:
        call("DELETE", f"/api/habits/{habit_id}")
    if journal_id:
        call("DELETE", f"/api/journals/{journal_id}")
    if insight_id:
        call("DELETE", f"/api/insights/{insight_id}")
    if goal_id:
        call("DELETE", f"/api/goals/{goal_id}")
    if conv_id:
        call("DELETE", f"/api/conversations/{conv_id}")

    # ---- 知识库 / RAG ----
    call(
        "POST",
        "/api/knowledge/preview-chunks",
        {
            "content": "# 冒烟\n\n这是分块预览的测试内容，验证结构感知切分。\n\n## 第二节\n\n再来一段。",
            "chunk_size": 200,
            "chunk_overlap": 40,
        },
        note="分块预览",
    )
    kn_doc = call(
        "POST",
        "/api/knowledge/documents",
        {
            "title": f"冒烟知识库 {stamp}",
            "content": (
                "# 冒烟测试文档\n\n## 第一节\n\n这是冒烟测试用的知识库文档，讲的是接口联调里的跨域问题。\n\n"
                "## 第二节\n\n还有一段关于数据库索引的内容，讲最左前缀。"
            ),
            "doc_type": "note",
        },
        note="导入知识库文档",
    )
    kn_id = (kn_doc or {}).get("id")
    if kn_id:
        call("GET", f"/api/knowledge/documents/{kn_id}", note="文档详情")
        call("GET", f"/api/knowledge/documents/{kn_id}/chunks", note="文档分块")
        call("PATCH", f"/api/knowledge/documents/{kn_id}", {"tags": "smoke"}, note="改文档标签")
    call("GET", "/api/knowledge/documents", note="文档列表")
    call("GET", "/api/knowledge/stats", note="知识库统计")
    call("GET", "/api/knowledge/embedder", note="向量来源")
    call("POST", "/api/knowledge/search", {"query": "接口联调跨域", "limit": 3}, note="检索调试")
    call("POST", "/api/knowledge/reindex", {"doc_id": kn_id} if kn_id else {}, note="重建索引")
    kn_case = call(
        "POST",
        "/api/knowledge/eval/cases",
        {"query": "接口联调跨域", "expect_ids": [kn_id] if kn_id else []},
        note="建评测用例",
    )
    call("GET", "/api/knowledge/eval/cases", note="评测用例列表")
    call("POST", "/api/knowledge/eval/run", {"k": 3}, note="跑评测")
    if kn_case:
        call("DELETE", f"/api/knowledge/eval/cases/{kn_case['id']}", note="删评测用例")
    if kn_id:
        call("DELETE", f"/api/knowledge/documents/{kn_id}", note="删知识库文档")

    # ---- 回答忠实度 ----
    call(
        "POST",
        "/api/knowledge/faithfulness",
        {
            "answer": "跨域是因为没配 CORS 白名单 [1]。实测准确率 92.3% [1]。",
            "citations": [
                {
                    "ref": 1,
                    "title": "冒烟原文",
                    "snippet": "跨域是因为后端没配 CORS 白名单，实测准确率 89.1%。",
                }
            ],
        },
        note="离线核验忠实度",
    )
    faith_recent = call("GET", "/api/knowledge/faithfulness/recent?limit=5", note="最近回答忠实度")
    if faith_recent:
        call("GET", f"/api/knowledge/faithfulness/{faith_recent['items'][0]['id']}", note="忠实度明细")

    # ---- 主动访谈 ----
    call("GET", "/api/interview/gaps", note="访谈缺口")
    call("POST", "/api/interview/refresh", note="重扫缺口")
    call("GET", "/api/interview/stats", note="访谈统计")
    call("GET", "/api/interview/history", note="访谈历史")
    # 造一个空目标，确保有可回答的缺口；答完再删
    gap_goal = call(
        "POST", "/api/goals", {"title": f"冒烟访谈目标 {stamp}", "domain": "knowledge"}, note="访谈用空目标"
    )
    gap_goal_id = (gap_goal or {}).get("id")
    if gap_goal_id:
        call("POST", "/api/interview/refresh", note="重扫出缺口")
        mine = [
            g
            for g in (call("GET", "/api/interview/gaps") or [])
            if g.get("subject") == f"goal:{gap_goal_id}"
        ]
        if mine:
            call("POST", f"/api/interview/gaps/{mine[0]['id']}/answer", {"key": "split"}, note="回答缺口")
        # 第二个目标用来验证「先放着」
        gap_goal2 = call(
            "POST", "/api/goals", {"title": f"冒烟静默目标 {stamp}", "domain": "mind"}, note="静默用空目标"
        )
        gid2 = (gap_goal2 or {}).get("id")
        if gid2:
            call("POST", "/api/interview/refresh", note="重扫出第二个缺口")
            mine2 = [
                g
                for g in (call("GET", "/api/interview/gaps") or [])
                if g.get("subject") == f"goal:{gid2}"
            ]
            if mine2:
                call("POST", f"/api/interview/gaps/{mine2[0]['id']}/dismiss?days=7", note="先放着")
            call("DELETE", f"/api/goals/{gid2}", note="清理静默目标")
        call("DELETE", f"/api/goals/{gap_goal_id}", note="清理访谈目标")

    # ---- What-if 沙盘 ----
    call("GET", "/api/simulate/baseline", note="沙盘基线")
    call(
        "POST",
        "/api/simulate/run",
        {
            "horizon_days": 90,
            "extra_minutes_per_day": 30,
            "extra_tasks_per_week": 2,
            "focus_domain": "knowledge",
        },
        note="跑沙盘",
    )
    call(
        "POST",
        "/api/simulate/solve",
        {"domain": "knowledge", "target_score": 88, "horizon_days": 90},
        note="沙盘反解",
    )

    # ---- Agent 行为评测 ----
    # compare 用 with_llm=false：纯模型那一路会真的调一遍 API，冒烟不该有成本
    call("GET", "/api/evals/cases", note="评测集")
    call("POST", "/api/evals/run", {"engine": "rule"}, note="跑评测（纯规则）")
    call("GET", "/api/evals/compare?with_llm=false", note="三引擎对比")

    # ---- 成本与降级 ----
    call("GET", "/api/cost/summary?days=7", note="成本总账")
    call("GET", "/api/cost/recent?limit=5", note="成本明细")

    # ---- 追问按钮（P18）：一次对话要返回 3~5 条 ----
    chat = call(
        "POST",
        "/api/agents/planner/chat",
        {"message": "帮我记一下明天下午三点前写完接口文档"},
        note="对话（含追问）",
    )
    followups = (chat or {}).get("suggestions") or []
    ok_chips = 3 <= len(followups) <= 5
    print(f"{'[PASS]' if ok_chips else '[FAIL]'} {'200' if ok_chips else '---'}  "
          f"{'POST':6} {'追问按钮数量':28} {len(followups)} 条（要求 3~5）")
    results.append(
        ("POST", "追问按钮数量", 200 if ok_chips else 500, f"{len(followups)} 条")
    )

    # ---- 流式对话（P19）：事件序列完整，且 delta 累加等于最终正文 ----
    # 用 httpx.stream 而不是 call()：call() 会把响应体整个读进内存再返回，
    # 对 SSE 来说等于把「流」测成了「一次性返回」，测不出任何东西。
    kinds: list[str] = []
    streamed = ""
    final_body = ""
    cur = ""
    try:
        with httpx.stream(
            "POST",
            f"{BASE}/api/agents/planner/chat/stream",
            json={"message": "今天有什么要做的"},
            timeout=180.0,
        ) as resp:
            sse_status = resp.status_code
            for line in resp.iter_lines():
                if line.startswith("event:"):
                    cur = line[6:].strip()
                    kinds.append(cur)
                elif line.startswith("data:"):
                    item = json.loads(line[5:].strip())
                    if cur == "delta":
                        streamed += item.get("text", "")
                    elif cur == "done":
                        final_body = (item.get("message") or {}).get("content", "")
    except Exception as exc:  # noqa: BLE001
        sse_status = 0
        print(f"[FAIL] ERR    POST   {'/api/agents/planner/chat/stream':42s} {exc}")

    ok_sse = (
        sse_status == 200
        and kinds[:1] == ["start"]
        and kinds[-1:] == ["done"]
        and kinds.count("delta") >= 10
        and bool(final_body)
        and streamed.strip() == final_body.strip()
    )
    print(
        f"{'[PASS]' if ok_sse else '[FAIL]'} {sse_status if ok_sse else '---'}  "
        f"{'POST':6s} {'/api/agents/planner/chat/stream':42s} "
        f"{len(kinds)} 事件 / {kinds.count('delta')} 片 delta"
    )
    results.append(
        ("POST", "/api/agents/planner/chat/stream", 200 if ok_sse else 500, f"{len(kinds)} 事件")
    )

    # ---- 汇总 ----
    total = len(results)
    passed = len([r for r in results if r[2] == 200])
    print("=" * 78)
    print(f"总计 {total} 个请求 · 通过 {passed} · 失败 {total - passed}")
    if passed != total:
        print("失败明细：")
        for m, p, c, d in results:
            if c != 200:
                print(f"  {m} {p} -> {c} {d}")
        return 1
    print("全部接口返回 200 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
