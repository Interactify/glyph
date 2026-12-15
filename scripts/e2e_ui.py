"""UI e2e: load the real frontend in a browser, drive a task through it, and
confirm Layout B renders, the activity rail fills, and the assistant answers.

Requires the Vite dev server (localhost:5273) and the backend (:8765) running.
"""
import asyncio

from playwright.async_api import async_playwright

UI = "http://localhost:5273"
SHOT = "/tmp/glyph-ui.png"


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1280, "height": 820})
        await page.goto(UI)

        # Layout B renders: three panes
        await page.wait_for_selector("text=Projekter")
        await page.wait_for_selector("text=Samtale — Session 1")
        await page.wait_for_selector("text=Aktivitet")
        print("✓ Layout B rendered (sidebar / conversation / activity)")

        # Drive a fast shell task through the UI
        task = ("Run the shell command: echo glyph-ui-ok > /tmp/glyph-ui.txt , "
                "then tell me it is done.")
        await page.fill("input", task)
        await page.click("text=Send")
        print("✓ task submitted via UI")

        # An activity row should show a successful tool call
        await page.wait_for_selector("text=exit 0", timeout=180_000)
        print("✓ activity rail shows a completed tool call (exit 0)")

        # The assistant should produce a final message bubble (🤖)
        await page.wait_for_selector("text=🤖", timeout=180_000)
        print("✓ assistant replied in the conversation")

        await page.screenshot(path=SHOT, full_page=True)
        print(f"✓ screenshot saved to {SHOT}")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
