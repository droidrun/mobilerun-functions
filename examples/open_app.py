"""Open an installed Android app and read the focused app."""

from pydantic import BaseModel

from mobilerun_functions import Context, Device, script


class Input(BaseModel):
    package: str = "com.android.settings"


class Output(BaseModel):
    foreground_app: str | None


@script(device=Device())
async def open_app(ctx: Context, inp: Input) -> Output:
    assert ctx.device is not None
    await ctx.device.start_app(inp.package)
    observation = await ctx.device.observe()
    return Output(foreground_app=observation.focused_app)
