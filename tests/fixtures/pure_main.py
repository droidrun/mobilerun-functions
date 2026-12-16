from pydantic import BaseModel

from mobilerun_functions import Context, script


class Input(BaseModel):
    goal: str


@script()
async def main(ctx: Context, inp: Input) -> dict:
    return {"goal": inp.goal}
