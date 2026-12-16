"""Return screenshot metadata, not the image, which can contain secrets."""

from io import BytesIO

from PIL import Image

from mobilerun_functions import Context, Device, script


@script(device=Device())
async def screenshot(ctx: Context) -> dict:
    assert ctx.device is not None
    data = await ctx.device.screenshot_bytes()
    with Image.open(BytesIO(data)) as image:
        return {"width": image.width, "height": image.height, "format": image.format}
