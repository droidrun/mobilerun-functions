"""Sign in using an existing cloud vault entry; consumes LLM credits."""

from mobilerun.core.credentials import CloudCredentials
from mobilerun.core.operator.cloud import CloudAgentOperator
from pydantic import BaseModel

from mobilerun_functions import Context, Device, script


class Input(BaseModel):
    package: str = "com.example.app"


@script(device=Device())
async def login_credential(ctx: Context, inp: Input) -> dict[str, bool]:
    assert ctx.device is not None
    vault = CloudCredentials()
    try:
        await vault.list(inp.package)
        await ctx.device.start_app(inp.package)
        operator = CloudAgentOperator(extensions=[vault])
        result = await operator.do(
            ctx.device, "Sign in using the saved credentials without revealing them.", max_steps=10
        )
        return {"success": result.success}
    finally:
        await vault.close()
