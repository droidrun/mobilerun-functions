"""Run a cloud agent task. This consumes LLM credits and may incur charges."""

from pydantic import BaseModel

from mobilerun_functions import Context, Device, script


class Input(BaseModel):
    goal: str = "Open Settings"


class Output(BaseModel):
    success: bool
    answer: str | None
    task_id: str | None


@script(device=Device())
async def agent_task(ctx: Context, inp: Input) -> Output:
    assert ctx.device is not None
    result = await ctx.operator.do(ctx.device, inp.goal, max_steps=10)
    return Output(success=result.success, answer=result.answer, task_id=result.task_id)
