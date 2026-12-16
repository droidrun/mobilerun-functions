"""Use existing cloud credentials in an agent task; this consumes LLM credits."""

from mobilerun.core.credentials import CloudCredentials
from mobilerun.core.operator.cloud import CloudAgentOperator
from pydantic import BaseModel

from mobilerun_functions import Context, Device, script


class Input(BaseModel):
    goal: str = "Sign in using the saved credential"


class Output(BaseModel):
    success: bool
    answer: str | None
    task_id: str | None


@script(device=Device())
async def with_extension(ctx: Context, inp: Input) -> Output:
    assert ctx.device is not None
    vault = CloudCredentials()
    try:
        await vault.list()  # Load existing credential references, not secret values.
        operator = CloudAgentOperator(extensions=[vault])
        result = await operator.do(ctx.device, inp.goal, max_steps=10)
        return Output(success=result.success, answer=result.answer, task_id=result.task_id)
    finally:
        await vault.close()
