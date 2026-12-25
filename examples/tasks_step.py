"""Run one explicit agent step to check the screen.

Tasks is declared in requires so the caller sees it. Prefer deterministic device
calls where possible; agent steps must not be hidden.

Cloud devices need MOBILERUN_API_KEY and the [device] extra. Local devices use
--device-target local with the [local] extra. This Tasks example requires a cloud device
and --cloud when using the Functions CLI.

For a direct local run:
pip install "mobilerun-agents>0.1.0"
python examples/tasks_step.py

python -m mobilerun_functions inspect examples/tasks_step.py
python -m mobilerun_functions run examples/tasks_step.py \
  --input-file in.json --result-file out.json \
  --cloud --device-id YOUR_DEVICE_ID

Bindings: none.
"""

from pydantic import BaseModel

from mobilerun_functions import Context, Device, Tasks, script, wait_or_stop


class Input(BaseModel):
    package: str = "com.example.app"


class Check(BaseModel):
    signed_in: bool


class Output(BaseModel):
    signed_in: bool


class Ctx(Context):
    device: Device
    tasks: Tasks


@script
async def main(input: Input, ctx: Ctx) -> Output:
    await ctx.device.start_app(input.package)
    result = await wait_or_stop(await ctx.tasks.run(
        task="Check whether the screen shows a signed-in account; do not change anything.",
        device_id=ctx.device.id,
        output_schema=Check,
        max_steps=5,
    ))
    return Output(
        signed_in=result.status == "completed"
        and result.output is not None
        and Check.model_validate(result.output).signed_in
    )


if __name__ == "__main__":  # local run only, the platform ignores this block
    import asyncio

    from mobilerun import Tasks as LocalTasks
    from mobilerun_agents import MobilerunAgent
    from mobilerun_core import LocalDevices

    from mobilerun_functions import RunInfo

    async def local() -> None:
        async with await LocalDevices().get("emulator-5554") as phone:
            tasks = LocalTasks(device=phone, agent=MobilerunAgent())
            print(await main(Input(), Ctx(RunInfo(), device=phone, tasks=tasks)))

    asyncio.run(local())
