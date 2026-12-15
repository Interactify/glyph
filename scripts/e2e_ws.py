"""End-to-end check: connect to a running Glyph backend over the real WebSocket,
send a task, and verify the agent drives a tool to completion with the real model.

Usage: python scripts/e2e_ws.py "task text"
"""
import asyncio
import json
import sys

import websockets

WS = "ws://127.0.0.1:8765/ws"


async def main():
    task = " ".join(sys.argv[1:]) or "Go to https://example.com and tell me the main heading."
    async with websockets.connect(WS) as ws:
        await ws.send(json.dumps({"type": "user_message", "text": task}))
        seen, tool_oks, final = [], [], None
        while True:
            evt = json.loads(await asyncio.wait_for(ws.recv(), timeout=300))
            seen.append(evt["type"])
            if evt["type"] == "tool_call_start":
                print(f"  → {evt['tool']}({evt['args_raw']})", flush=True)
            elif evt["type"] == "tool_call_result":
                print(f"  {'✓' if evt['ok'] else '✗'} {evt['summary']}", flush=True)
                tool_oks.append(evt["ok"])
            elif evt["type"] == "assistant_message_complete":
                final = evt["content"]
            elif evt["type"] in ("run_finished", "run_error"):
                break

    print("\n--- result ---")
    print("final:", final)
    assert seen[0] == "run_started", seen
    assert "tool_call_result" in seen, seen
    assert any(tool_oks), "no successful tool call"
    assert seen[-1] == "run_finished", f"ended with {seen[-1]}"
    print("E2E OK — events:", seen)


if __name__ == "__main__":
    asyncio.run(main())
