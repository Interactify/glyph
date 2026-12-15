"""M3 UI e2e: two sessions, two queued tasks, one employee drains the queue.

Requires backend on :8765 serving the built UI.
"""
import asyncio
import os

from playwright.async_api import async_playwright

UI = "http://127.0.0.1:8765/"
FILE_A, FILE_B = "/tmp/glyph-m3-a.txt", "/tmp/glyph-m3-b.txt"


async def enqueue(page, text):
    await page.fill("input", text)
    await page.click("text=Send")


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        page = await b.new_page(viewport={"width": 1280, "height": 820})
        await page.goto(UI)
        await page.wait_for_selector("text=Default")

        # session 1 + task A
        await page.click("text=＋ ny session")
        await page.wait_for_selector("input:not([disabled])")
        await enqueue(page, "Run the shell command: echo m3-a > /tmp/glyph-m3-a.txt — then say done.")

        # session 2 + task B (queues behind A; one employee, one at a time)
        await page.click("text=＋ ny session")
        await page.wait_for_selector("input:not([disabled])")
        await enqueue(page, "Run the shell command: echo m3-b > /tmp/glyph-m3-b.txt — then say done.")

        # wait for the queue to drain (both side effects appear)
        for _ in range(120):
            if os.path.exists(FILE_A) and os.path.exists(FILE_B):
                break
            await page.wait_for_timeout(1000)

        await page.screenshot(path="/tmp/glyph-m3.png")
        await b.close()

    assert os.path.exists(FILE_A), "task A never ran"
    assert os.path.exists(FILE_B), "task B never ran (queue did not drain)"
    print("E2E OK — two queued tasks both completed via the single worker")


if __name__ == "__main__":
    asyncio.run(main())
