"""Open an app and return the text reported by its visible screen.

Cloud devices need MOBILERUN_API_KEY and the [device] extra. Local devices use
--device-target local with the [local] extra.

python -m mobilerun_functions inspect examples/device_read_screen.py
python -m mobilerun_functions run examples/device_read_screen.py \
  --input-file in.json --result-file out.json \
  --device-id YOUR_DEVICE_ID

Bindings: none.
"""

from mobilerun_core import AsyncDevice
from pydantic import BaseModel

from mobilerun_functions import Context, script


class Input(BaseModel):
    package: str = "com.example.app"


class Output(BaseModel):
    texts: list[str]


class Ctx(Context):
    device: AsyncDevice


@script
async def main(input: Input, ctx: Ctx) -> Output:
    await ctx.device.start_app(input.package)
    screen = await ctx.device.observe(screenshot=False)
    return Output(texts=[node.text for node in screen.elements or () if node.text])
