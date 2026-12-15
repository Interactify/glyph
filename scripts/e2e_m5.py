"""M5 e2e: a project secret reaches the shell as an env var (without being dumped
into the prompt), verified end-to-end with the real model through the UI.
"""
import asyncio

from playwright.async_api import async_playwright

UI = "http://127.0.0.1:8765/"
SECRET_VALUE = "GLYPHSECRET123"


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        page = await b.new_page(viewport={"width": 1280, "height": 820})
        await page.goto(UI)
        await page.wait_for_selector("text=Default")

        # add a project secret via the Variabler panel
        await page.click("text=🔑 Variabler")
        await page.wait_for_selector("text=Variabler & secrets")
        await page.locator("input").first.fill("GREETING")
        await page.fill('input[placeholder="værdi"]', SECRET_VALUE)
        await page.click('button:has-text("Gem")')
        await page.wait_for_selector("text=GREETING")
        await page.screenshot(path="/tmp/glyph-vars.png")
        print("✓ project secret saved (masked in UI)")

        # run a task that uses it via $GREETING
        await page.click("text=＋ ny session")
        await page.wait_for_selector("input[placeholder*='opgave']", timeout=15_000)
        await page.fill(
            "input[placeholder*='opgave']",
            "Run the shell command: echo $GREETING — then tell me exactly what it printed.",
        )
        await page.click('button:has-text("Send")')
        # confirm the task was actually submitted
        await page.wait_for_selector("text=echo $GREETING", timeout=15_000)
        await page.wait_for_selector(f"text={SECRET_VALUE}", timeout=180_000)
        print("✓ secret reached the shell via env and was used by the agent")

        await page.screenshot(path="/tmp/glyph-m5.png")
        await b.close()


if __name__ == "__main__":
    asyncio.run(main())
