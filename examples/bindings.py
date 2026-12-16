"""Combined device, credential, mailbox, proxy, Tasks and AI demonstration.

python -m mobilerun_functions inspect examples/bindings.py
python -m mobilerun_functions run examples/bindings.py \
  --input-file in.json --result-file out.json \
  --cloud --device-id YOUR_DEVICE_ID --bindings-file examples/bindings/bindings.yaml

Bindings: examples/bindings/bindings.yaml. Replace its account name and mailbox ID
with existing resources. Without --cloud, Tasks is unavailable.
For focused demonstrations, see the other examples in this directory.
"""

from mobilerun_core import AsyncDevice
from pydantic import BaseModel

from mobilerun_functions import (
    AI,
    Context,
    Credential,
    Mailbox,
    Proxy,
    ScriptError,
    Tasks,
    binding,
    script,
)


class Input(BaseModel):
    package: str = "com.example.app"


class Output(BaseModel):
    success: bool


class Confirmation(BaseModel):
    confirmed: bool


class Ctx(Context):
    device: AsyncDevice
    credentials: Credential = binding(package="com.example.app")
    mailbox: Mailbox
    proxy: Proxy
    tasks: Tasks
    ai: AI


@script
async def main(input: Input, ctx: Ctx) -> Output:
    await ctx.device.start_app(input.package)
    screen = await ctx.device.observe(screenshot=False)
    matches = screen.find_nodes(text="Password")
    if not matches:
        raise ScriptError("field_missing", "No Password field is visible")
    await ctx.device.tap_element(matches[0])
    await ctx.credentials.type_field(ctx.device, "password")
    async with ctx.ai.openai() as client:
        reply = await client.chat.completions.create(
            model="openai/gpt-4o",
            messages=[{"role": "user", "content": "Say hello in one word"}],
        )
    ctx.log.info(reply.choices[0].message.content)
    code = await ctx.mailbox.wait_for_code()
    await ctx.device.type(code)
    check = await ctx.tasks.run(
        "Check whether the confirmation completed successfully",
        device=ctx.device,
        output=Confirmation,
    )
    return Output(success=check.success and check.output is not None and check.output.confirmed)
