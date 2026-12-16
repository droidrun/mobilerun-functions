from pydantic import BaseModel

from mobilerun_functions import Context, Device, script


class Input(BaseModel):
    goal: str
    max_steps: int = 10


@script(device=Device())
async def main(ctx: Context, inp: Input) -> dict:
    return {"goal": inp.goal, "max_steps": inp.max_steps, "device": ctx.device is not None}
