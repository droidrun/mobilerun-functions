"""Type two credential fields without reading or returning their values.

The example app must expose Username and Password fields. Copy the credentials
sample to examples/credentials.yaml with mode 600 before running.

Cloud devices need MOBILERUN_API_KEY and the [device] extra. Local devices use
--device-target local with the [local] extra.

python -m mobilerun_functions inspect examples/login_credential.py
python -m mobilerun_functions run examples/login_credential.py \
  --input-file in.json --result-file out.json \
  --device-id YOUR_DEVICE_ID \
  --bindings-file examples/bindings/login_credential.yaml

Bindings: examples/bindings/login_credential.yaml.
"""

from mobilerun_core import AsyncDevice
from pydantic import BaseModel

from mobilerun_functions import Context, Credential, ScriptError, binding, script


class Input(BaseModel):
    pass


class Output(BaseModel):
    typed: bool


class Ctx(Context):
    device: AsyncDevice
    login: Credential = binding(package="com.example.app")


@script
async def main(input: Input, ctx: Ctx) -> Output:
    await ctx.device.start_app("com.example.app")
    for label, field in [("Username", "username"), ("Password", "password")]:
        screen = await ctx.device.observe(screenshot=False)
        matches = screen.find_nodes(text=label)
        if not matches:
            raise ScriptError("field_missing", f"No {label} field is visible")
        await ctx.device.tap_element(matches[0])
        await ctx.login.type_field(ctx.device, field)
    return Output(typed=True)
