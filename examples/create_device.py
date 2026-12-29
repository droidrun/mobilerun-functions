"""Create a cloud phone and return the text on its screen.

Set MOBILERUN_API_KEY with device create, read, control and delete permissions.
A running device costs money until it is terminated.

python -m mobilerun_functions inspect examples/create_device.py
python -m mobilerun_functions run examples/create_device.py \
  --input-file in.json --result-file out.json

Bindings file: none.
"""

import asyncio

from pydantic import BaseModel

from mobilerun_functions import Context, Devices, script


class Input(BaseModel):
    name: str = "worker"


class Output(BaseModel):
    texts: list[str]


class Ctx(Context):
    devices: Devices


@script
async def main(input: Input, ctx: Ctx) -> Output:
    phone = await ctx.devices.create(
        name=input.name, device_type="android_cloud_phone", billing="minute"
    )
    try:
        await phone.start_app("com.android.settings")
        # Give the app's first screen a moment to render.
        await asyncio.sleep(3)
        screen = await phone.observe(screenshot=False)
        return Output(texts=[node.text for node in screen.elements or () if node.text])
    finally:
        await ctx.devices.terminate(phone.id)
