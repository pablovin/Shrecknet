"""Inspect a completed Ledger Architect run and apply explicitly reviewed JSON."""
import asyncio
import os
from importlib import import_module
from pathlib import Path

from shrecknet_client import Shrecknet
from shrecknet_client.architect_ledger import LedgerApproval

ensure_user_and_login = import_module("python_sdk.examples.01_login_and_user_creation.00_user_registration").ensure_user_and_login


async def main() -> None:
    run_id = os.environ["SHRECKNET_ARCHITECT_RUN_ID"]
    async with Shrecknet(base_url=os.getenv("SHRECKNET_BASE_URL", "http://localhost:8100")) as sdk:
        await ensure_user_and_login(sdk)
        await sdk.architect.wait_for_analysis(run_id)
        review = await sdk.architect.review_ledger(run_id)
        print(review.model_dump_json(indent=2))
        decisions = os.getenv("SHRECKNET_ARCHITECT_APPROVAL_JSON")
        if not decisions:
            print("Review the plan, then set SHRECKNET_ARCHITECT_APPROVAL_JSON to an explicit approval file.")
            return
        approval = LedgerApproval.model_validate_json(Path(decisions).read_text())
        if input("Apply these reviewed narrative decisions? Type APPLY: ") != "APPLY":
            return
        result = await sdk.architect.apply_ledger(run_id, approval)
        print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    asyncio.run(main())
