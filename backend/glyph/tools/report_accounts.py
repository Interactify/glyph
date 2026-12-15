"""`report_accounts` — how the session that creates Glyph's beta accounts ends: where to sign in and
the usernames it created. The passwords never pass through here: code made them and code signs in
with them to prove the accounts work (github/desk_accounts.prove_and_store)."""
from __future__ import annotations

from pydantic import BaseModel, Field

from glyph.tools.base import Tool


class ReportAccountsArgs(BaseModel):
    sign_in_url: str = Field(..., description="The beta page where a user signs in (https://…).")
    user_username: str = Field(..., description="The ordinary user's username or email you created.")
    admin_username: str = Field(default="", description="The admin's username or email you created.")


class ReportAccountsTool(Tool):
    name = "report_accounts"
    description = ("Finish: the beta sign-in page and the usernames you created. Never the passwords — Glyph "
                   "has them and signs in itself to check the accounts work.")
    args_model = ReportAccountsArgs
    ends_turn_on_ok = False

    async def run(self, args: ReportAccountsArgs) -> dict:
        return {"ok": True, "report": args.model_dump()}
