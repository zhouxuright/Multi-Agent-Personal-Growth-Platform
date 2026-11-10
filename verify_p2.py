import asyncio, json, os
from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:4173"
OUT = "D:/Multi-Agent Personal Growth Management Platform/.shots"
os.makedirs(OUT, exist_ok=True)

async def main():
    errors, warns = [], []
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        ctx = await b.new_context(viewport={"width": 1500, "height": 960})
        page = await ctx.new_page()
        page.on("console", lambda m: (
            errors.append(f"[console.{m.type}] {m.text}") if m.type == "error"
            else warns.append(f"[console.{m.type}] {m.text}") if m.type == "warning" else None
        ))
        page.on("pageerror", lambda e: errors.append(f"[pageerror] {e}"))

        await page.goto(BASE, wait_until="networkidle")
        await page.wait_for_selector(".bell", timeout=15000)
        await page.screenshot(path=f"{OUT}/01-dashboard.png")
        print("STEP dashboard ok")

        # 通知中心
        await page.click(".bell")
        await page.wait_for_selector(".notif", timeout=10000)
        n = await page.locator(".notif").count()
        unread = await page.locator(".notif.unread").count()
        print(f"STEP notif drawer: {n} items, {unread} unread")
        await page.screenshot(path=f"{OUT}/02-notif-drawer.png")

        await page.locator(".notif-head").first.click()
        await page.wait_for_selector(".notif-body", timeout=8000)
        await page.screenshot(path=f"{OUT}/03-notif-expanded.png")
        print("STEP notif expand ok")

        # 触发一次主动推送
        await page.get_by_role("button", name="检查习惯缺口").click()
        await page.wait_for_timeout(9000)
        n2 = await page.locator(".notif").count()
        print(f"STEP trigger habit_alert: {n} -> {n2}")
        await page.screenshot(path=f"{OUT}/04-notif-after-trigger.png")

        await page.keyboard.press("Escape")
        await page.mouse.click(60, 500)
        await page.wait_for_timeout(600)

        # Agent 圆桌
        await page.get_by_role("button", name="Agent 团队").click()
        await page.wait_for_selector(".debate-input", timeout=10000)
        await page.wait_for_timeout(800)
        await page.screenshot(path=f"{OUT}/05-agents.png", full_page=True)
        print("STEP agents page ok")

        await page.locator(".debate-presets .chip").nth(1).click()
        await page.wait_for_selector(".rounds .round", timeout=120000)
        await page.wait_for_timeout(1200)
        rounds = await page.locator(".rounds .round").count()
        concl = await page.locator(".debate-conclusion").count()
        print(f"STEP debate: {rounds} rounds, conclusion={concl}")
        await page.screenshot(path=f"{OUT}/06-debate.png", full_page=True)

        # 习惯页守夜卡片
        await page.get_by_role("button", name="习惯引擎").click()
        await page.wait_for_selector(".habit-card", timeout=15000)
        await page.wait_for_timeout(900)
        guardian = await page.locator(".guardian-card").count()
        print(f"STEP habits: guardian-card={guardian}")
        if guardian:
            await page.locator(".guardian-card button:has-text('展开')").click()
            await page.wait_for_selector(".guardian-body", timeout=8000)
        await page.screenshot(path=f"{OUT}/07-habits.png", full_page=True)

        # PWA
        sw = await page.evaluate("""async () => {
          if (!('serviceWorker' in navigator)) return 'unsupported'
          const regs = await navigator.serviceWorker.getRegistrations()
          return regs.map(r => (r.active ? 'active' : r.installing ? 'installing' : 'waiting') + ':' + r.scope)
        }""")
        man = await page.evaluate("""() => {
          const l = document.querySelector('link[rel=manifest]')
          return l ? l.href : null
        }""")
        print("STEP sw:", sw)
        print("STEP manifest:", man)

        await b.close()

    print("\n=== ERRORS ===")
    for e in errors[:20]:
        print(e)
    print(f"total errors: {len(errors)}")
    print("\n=== WARNINGS ===")
    for w in warns[:10]:
        print(w)

asyncio.run(main())
