"""Check a screen with a structured agent step; consumes LLM credits."""

from pydantic import BaseModel

from mobilerun_functions import Context, Device, script


class Check(BaseModel):
    signed_in: bool


@script(device=Device())
async def tasks_step(ctx: Context) -> Check:
    assert ctx.device is not None
    result = await ctx.operator.do(
        ctx.device,
        "Check whether a signed-in account is visible; do not change anything.",
        output=Check,
        max_steps=5,
    )
    return Check(signed_in=bool(result.success and result.output and result.output.signed_in))
