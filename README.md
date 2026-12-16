# Mobilerun Functions

Write Python functions. Deploy and run them on Mobilerun.

## Quick start

```python
# shopping.py
from pydantic import BaseModel
from mobilerun_functions import Context, Device, script


class Input(BaseModel):
    query: str


class Output(BaseModel):
    query: str


@script(device=Device(country="DE"))
async def search(ctx: Context, inp: Input) -> Output:
    assert ctx.device is not None
    await ctx.device.wait(1)
    return Output(query=inp.query)
```

```sh
pip install mobilerun-functions
mobilerun function deploy shopping.py
mobilerun function run search --input '{"query":"coffee"}'
```

Deployment prompts before possible charges; pass `--yes` for unattended use. Call the deployed function from Python:

```python
result = await search.start(Input(query="coffee"))  # or search.start(query="coffee")
```

`.start()` waits for the result and requires a deployed, ready version. Pure functions
without `device=Device(...)` need no device.

## Device

The resolver selects ready subscription devices first, then already-running
pay-as-you-go devices. It never creates or starts a device. For the CLI, pass
`--device ID` to select a device explicitly.

## Cron

```python
from mobilerun_functions import Cron


@script(
    device=Device(country="DE"),
    schedule=Cron("0 9 * * *", timezone="Europe/Berlin", input={"query": "coffee"}),
)
async def price_check(ctx: Context, inp: Input) -> dict:
    return {"checked": True}
```

Deploying creates or updates the schedule. Scheduled executions consume credits and a phone can incur charges. Deleting a function offers to delete its `-schedule` routine too.

## Naming

The deployed name is the `name=` override, or the Python function name with
underscores changed to hyphens. The scheduled routine is `<name>-schedule`. Deploy warns when the name already exists from
another file; review the target before updating it.

## Webhook

A scheduled function can declare `webhook=endpoint`, where `endpoint` is a
framework `WebhookEndpoint` you own. A webhook requires `schedule=`. Deploy
adds a final emit step that posts the function output on success only; failures
send nothing. Server delivery depends on the backend's emit-webhook setting.
See [the scheduled demo](examples/shopping_app.py) for an endpoint placeholder.

## Context

`ctx.device` is the connected device or `None`. `ctx.extensions` contains declared extensions, `ctx.operator` is a per-run CloudAgentOperator, and `ctx.extension(ExtensionType)` returns the only extension of that type; it raises `LookupError` when none or several match (pick from `ctx.extensions` then). The runner closes extensions after execution. `await ctx.files.upload(name, data)` attaches a file of up to 50 MiB to the cloud run. Each call uses a new idempotency key; repeating the call can create another file.

The runner supplies one cloud operator per run, with cloud-native declared extensions. Inspection always declares a tasks requirement.

## Migrating legacy scripts

Declare inputs as a Pydantic model. Use `ctx.operator.do(ctx.device, ...)`
instead of `ctx.tasks`, and `ctx.extension(CloudMailbox)` instead of `ctx.mailbox`.
There is no `binding()`.

## Hosted worker contract

The worker accepts `python -m mobilerun_functions inspect FILE` and `python -m mobilerun_functions run FILE --input-file PATH --result-file PATH --run-id ID --attempt N --mode MODE --state-file PATH`, with optional `--device-id` and `--dataset-file`. Inspection prints JSON; runs write a JSON result envelope atomically to the result file. Exit codes: `0` success, `1` function failure, `2` invalid input, `3` invalid entry, `64` argument, input-file or result-file error.

For files containing multiple functions, deployment inserts `__mobilerun_entry__` to select the function in the hosted worker.

## Runtime

Hosted deployment targets runtime `r5`.

## Costs

Cloud phones, hosted runs, scheduled runs, extensions and agent/LLM calls may incur charges. Review the deploy plan and confirm before proceeding.

## Files

| Path | Purpose |
| --- | --- |
| `src/mobilerun_functions/function/` | Function declarations, execution, deployment and device resolution |
| `src/mobilerun_functions/cli/function/` | User-facing function commands |
| `src/mobilerun_functions/cli/worker/` | Hosted worker protocol |
| `tests/unit/` | Offline tests |
| `examples/` | [Runnable examples](examples/README.md) |
