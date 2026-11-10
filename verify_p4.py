"""P4 验证：Agent 工具调用（建任务 → 撤销）。"""
import asyncio
import sys

from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:4173"
OUT = ".shots"
errors: list[str] = []


def step(msg: str) -> None:
    print("STEP", msg, flush=True)


async def main() -> None:
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        pg = await (await b.new_context(viewport={"width": 1500, "height": 1000})).new_page()
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

        await pg.goto(BASE, wait_until="networkidle")
        await pg.wait_for_selector(".bell", timeout=20000)
        await pg.get_by_role("button", name="Agent 团队").click()
        await pg.wait_for_selector(".tool-grid", timeout=15000)
        step(f"tool chips = {await pg.locator('.tool-chip').count()}")
        await pg.wait_for_timeout(600)
        await pg.screenshot(path=f"{OUT}/20-tools.png")

        # 打开阿序抽屉
        await pg.locator(".agent-card").first.click()
        await pg.wait_for_selector(".chat-input textarea", timeout=15000)
        await pg.wait_for_timeout(800)

        # 建任务
        await pg.fill(".chat-input textarea", "帮我建个任务：周四前写完竞品分析，优先级高一点")
        await pg.keyboard.press("Enter")
        await pg.wait_for_selector(".act-card", timeout=120000)
        await pg.wait_for_timeout(800)
        summary = await pg.locator(".act-summary").first.inner_text()
        state = await pg.locator(".act-state").first.inner_text()
        step(f"action = [{state}] {summary}")
        await pg.screenshot(path=f"{OUT}/21-action-card.png")

        # 撤销
        undo_btn = pg.locator(".act-undo").first
        step(f"undo button = {await undo_btn.count()}")
        await undo_btn.click()
        await pg.wait_for_timeout(1800)
        state2 = await pg.locator(".act-state").first.inner_text()
        summary2 = await pg.locator(".act-summary").first.inner_text()
        step(f"after undo = [{state2}] {summary2}")
        await pg.screenshot(path=f"{OUT}/22-undone.png")

        # 执行记录里应能看到动作
        await pg.get_by_role("button", name="执行记录").click()
        await pg.wait_for_timeout(900)
        n = await pg.locator(".tag:has-text('执行')").count()
        step(f"runs with actions = {n}")

        await b.close()

    print("\n=== ERRORS ===")
    print("total:", len(errors))
    for e in errors[:8]:
        print(" -", e[:180])


if __name__ == "__main__":
    asyncio.run(main())
    sys.exit(0)
