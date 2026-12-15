"""Computer use as a plugin package: Glyph sees and operates a named Mac app through Cua Driver.

Nothing in these tests may act on the person's desktop. The autouse net in tests/backend/conftest.py
(`_computer_never_touches_the_desktop`) makes the real driver unreachable, and every driver here is
an in-memory FastMCP fake (fake_cua.py)."""
