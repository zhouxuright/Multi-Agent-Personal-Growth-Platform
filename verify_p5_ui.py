"""P5 前端验证：全局记忆 / 反馈采纳率 / Handoff 转派。

跑法：先 `npm run dev`（或 `npm run preview`），然后
    python verify_p5_ui.py
可用环境变量 BASE 覆盖地址，默认 http://127.0.0.1:5173
"""
import asyncio
import os
import sys

from playwright.async_api import async_playwright

BASE = os.environ.get("BASE", "http://127.0.0.1:5173")
OUT = ".shots"
errors: list[str] = []


def step(msg: str) -> None:
    print("STEP", msg, flush=True)


async def main() -> None:
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        pg = await (await b.new_context(viewport={"width": 1500, "height": 1040})).new_page()
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

        await pg.goto(BASE, wait_until="networkidle")
        await pg.wait_for_selector(".bell", timeout=25000)
        await pg.get_by_role("button", name="Agent 团队").click()
        await pg.wait_for_selector(".q-grid", timeout=20000)
        step(f"采纳率面板条目 = {await pg.locator('.q-item').count()}")
        step(f"工具 chip = {await pg.locator('.tool-chip').count()}")
        await pg.wait_for_timeout(500)
        await pg.screenshot(path=f"{OUT}/30-quality.png", full_page=True)

        # ---- 记忆管理 ----
        await pg.locator(".agent-card").nth(2).click()  # 守夜
        await pg.wait_for_selector(".chat-input textarea", timeout=20000)
        await pg.get_by_role("button", name="长期记忆").click()
        await pg.wait_for_selector(".mem-intro", timeout=10000)
        await pg.wait_for_timeout(400)
        groups = await pg.locator(".mem-group").count()
        items = await pg.locator(".mem-item").count()
        step(f"记忆分组 = {groups} · 记忆条数 = {items}")
        await pg.screenshot(path=f"{OUT}/31-memory.png")

        # 新增一条全局约束
        await pg.get_by_role("button", name="＋ 新增记忆").click()
        await pg.wait_for_selector(".mem-form textarea", timeout=8000)
        await pg.fill(".mem-form textarea", "UI 验证：晚 11 点后不要提醒我做任何事")
        await pg.locator(".seg button", has_text="全局约束").click()
        await pg.locator(".mem-form .btn-primary").click()
        await pg.wait_for_timeout(1400)
        first_group = await pg.locator(".mem-item").first.inner_text()
        step(f"新增后第一条记忆 = {' '.join(first_group.split())[:60]}")
        await pg.screenshot(path=f"{OUT}/32-memory-add.png")

        # ---- 反馈 ----
        await pg.get_by_role("button", name="对话").click()
        await pg.wait_for_selector(".chat-input textarea", timeout=10000)
        await pg.fill(".chat-input textarea", "今天只剩 40 分钟，我该做哪件事？")
        await pg.keyboard.press("Enter")
        await pg.wait_for_selector(".fb-bar", timeout=180000)
        await pg.wait_for_timeout(500)
        await pg.locator(".fb-btn").first.click()  # 👍
        await pg.wait_for_timeout(1500)
        hint = await pg.locator(".fb-hint").first.inner_text()
        step(f"点赞后提示 = {hint}")
        await pg.screenshot(path=f"{OUT}/33-feedback-up.png")

        # 点踩 + 备注
        await pg.locator(".fb-btn").nth(1).click()
        await pg.wait_for_selector(".fb-box input", timeout=8000)
        await pg.fill(".fb-box input", "没考虑我只有 40 分钟")
        await pg.locator(".fb-box .btn-primary").click()
        await pg.wait_for_timeout(1800)
        hint2 = await pg.locator(".fb-hint").first.inner_text()
        step(f"点踩后提示 = {hint2}")
        await pg.screenshot(path=f"{OUT}/34-feedback-down.png")

        # 采纳率面板应刷新
        await pg.locator(".drawer-head .btn-ghost").click()
        await pg.wait_for_timeout(1200)
        pcts = await pg.locator(".q-pct").all_inner_texts()
        step(f"采纳率 = {pcts}")

        # ---- Handoff ----
        await pg.locator(".agent-card").nth(2).click()  # 守夜
        await pg.wait_for_selector(".chat-input textarea", timeout=20000)
        await pg.get_by_role("button", name="＋ 新对话").click()
        await pg.wait_for_timeout(400)
        await pg.fill(".chat-input textarea", "把我的运动计划转交给阿序重新排一下")
        await pg.keyboard.press("Enter")
        try:
            await pg.wait_for_selector(".act-card.handoff", timeout=180000)
        except Exception:
            await pg.screenshot(path=f"{OUT}/35-handoff-miss.png")
            step("未出现转交卡片，截图已保存")
            await b.close()
            print("\n=== ERRORS ===", len(errors))
            for e in errors[:8]:
                print(" -", e[:180])
            return
        summary = await pg.locator(".act-card.handoff .act-summary").first.inner_text()
        step(f"转交卡片 = {summary}")
        await pg.screenshot(path=f"{OUT}/35-handoff.png")

        await pg.locator(".act-jump").first.click()
        await pg.wait_for_timeout(1600)
        name = await pg.locator(".drawer-head .agent-name").inner_text()
        bubbles = await pg.locator(".msg-bubble").count()
        step(f"跳转后抽屉标题 = {name} · 消息数 = {bubbles}")
        await pg.screenshot(path=f"{OUT}/36-handoff-jump.png")

        await b.close()

    print("\n=== ERRORS ===")
    print("total:", len(errors))
    for e in errors[:8]:
        print(" -", e[:180])


if __name__ == "__main__":
    asyncio.run(main())
    sys.exit(0)
