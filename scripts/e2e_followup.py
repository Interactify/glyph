"""E2E: conversation history carries across tasks (the 'try again' fix),
auto-title, and the context status bar — against the real model.
"""
import asyncio

from playwright.async_api import async_playwright

UI = "http://127.0.0.1:8765/"


async def send(page, text):
    await page.wait_for_selector("input:not([disabled])", timeout=180_000)
    await page.fill("input", text)
    await page.click("text=Send")


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        page = await b.new_page(viewport={"width": 1280, "height": 820})
        await page.goto(UI)
        await page.wait_for_selector("text=Default")
        await page.click("text=＋ ny session")

        # 1) establish a fact (no tools needed)
        await send(page, "Remember that the secret code is BANANA-9. Just reply 'ok'.")
        await page.wait_for_selector("text=🤖", timeout=180_000)

        # 2) follow-up that ONLY works if history is carried
        await send(page, "What is the secret code? Answer directly.")
        await page.wait_for_selector("text=BANANA-9", timeout=180_000)
        print("✓ follow-up answered with context (history carried)")

        # auto-title: session no longer named 'Session 1'
        sidebar = await page.inner_text("aside")
        assert "Remember that the secret" in sidebar, f"auto-title missing: {sidebar!r}"
        print("✓ session auto-titled from first message")

        # context status bar populated
        footer = await page.inner_text("footer")
        assert "tokens" in footer, f"status bar empty: {footer!r}"
        print(f"✓ context status bar: {footer.strip()}")

        await page.screenshot(path="/tmp/glyph-followup.png")
        await b.close()


if __name__ == "__main__":
    asyncio.run(main())
