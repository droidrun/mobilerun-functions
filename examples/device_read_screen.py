"""Read visible text; observations can contain sensitive information."""

from pydantic import BaseModel

from mobilerun_functions import Context, Device, script


class Output(BaseModel):
    texts: list[str]


@script(device=Device())
async def read_screen(ctx: Context) -> Output:
    assert ctx.device is not None
    screen = await ctx.device.observe(screenshot=False)
    return Output(texts=[node.text for node in screen.elements or () if node.text])
