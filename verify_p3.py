"""P3 验证：命令面板 + 数据备份。"""
import asyncio
import os
import sys

from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:4173"
OUT = ".shots"
errors: list[str] = []
warns: list[str] = []


def step(msg: str) -> None:
    print("STEP", msg, flush=True)


async def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        ctx = await b.new_context(viewport={"width": 1500, "height": 980})
        pg = await ctx.new_page()
        pg.on("console", lambda m: errors.append(f"{m.type}: {m.text}") if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

        await pg.goto(BASE, wait_until="networkidle")
        await pg.wait_for_selector(".bell", timeout=20000)
        step("dashboard ok")

        # 1. 命令面板：快捷键唤起
        await pg.keyboard.press("Control+k")
        await pg.wait_for_selector(".cmdk", timeout=8000)
        step("cmdk open")
        n_pages = await pg.locator(".cmdk-item").count()
        step(f"cmdk page list = {n_pages}")

        # 2. 输入问题 → 预计 Agent 预览
        await pg.fill(".cmdk-input", "最近总是熬夜到两点，白天很累怎么办")
        await pg.wait_for_timeout(400)
        guess = await pg.locator(".cmdk-guess").first.inner_text()
        step(f"guess = {guess}")
        await pg.screenshot(path=f"{OUT}/10-cmdk-input.png")

        # 3. 回车提问
        await pg.keyboard.press("Enter")
        await pg.wait_for_selector(".cmdk-answer", timeout=120000)
        await pg.wait_for_timeout(600)
        answer = await pg.locator(".cmdk-answer-body").inner_text()
        step(f"answer len = {len(answer)}")
        step("answer head = " + (await pg.locator(".cmdk-answer-head").inner_text()).replace("\n", " | "))
        await pg.screenshot(path=f"{OUT}/11-cmdk-answer.png")

        # 4. ESC 关闭
        await pg.keyboard.press("Escape")
        await pg.wait_for_timeout(300)
        assert await pg.locator(".cmdk").count() == 0
        step("cmdk closed")

        # 5. 建任务流程
        await pg.keyboard.press("Control+k")
        await pg.wait_for_selector(".cmdk", timeout=8000)
        await pg.fill(".cmdk-input", "明天下午三点前写完接口文档，最高优先级")
        await pg.wait_for_timeout(300)
        await pg.keyboard.press("Control+Enter")
        await pg.wait_for_selector(".cmdk-confirm", timeout=60000)
        await pg.wait_for_timeout(400)
        fields = await pg.locator(".cmdk-field").all_inner_texts()
        step("parsed = " + " / ".join(f.replace("\n", ":") for f in fields))
        await pg.screenshot(path=f"{OUT}/12-cmdk-task.png")
        await pg.locator(".cmdk-confirm-actions .btn").first.click()
        await pg.wait_for_timeout(1500)
        step("task created")

        # 6. 侧栏 → 数据备份页
        await pg.get_by_role("button", name="数据备份").click()
        await pg.wait_for_selector(".export-card", timeout=15000)
        await pg.wait_for_timeout(1200)
        stats = await pg.locator(".mini-stat").all_inner_texts()
        step("backup stats = " + " | ".join(s.replace("\n", "=") for s in stats))
        dist = await pg.locator(".dist-row").count()
        step(f"dist rows = {dist}")
        await pg.screenshot(path=f"{OUT}/13-backup.png")

        # 7. 导出下载
        async with pg.expect_download(timeout=60000) as d1:
            await pg.get_by_role("button", name="下载 JSON").click()
        dl1 = await d1.value
        step(f"json download = {dl1.suggested_filename}")

        async with pg.expect_download(timeout=60000) as d2:
            await pg.get_by_role("button", name="下载 Markdown").click()
        dl2 = await d2.value
        step(f"md download = {dl2.suggested_filename}")

        await b.close()

    print("\n=== ERRORS ===")
    print("total errors:", len(errors))
    for e in errors[:10]:
        print(" -", e[:200])


if __name__ == "__main__":
    asyncio.run(main())
    sys.exit(0)
