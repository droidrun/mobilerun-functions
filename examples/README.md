# Function demos

Each module-level script uses `@script`. Its parameters are `ctx: Context` and,
optionally, one Pydantic input model. Run these commands from the repository root.
Device use can incur cloud charges; hosted functions consume credits.

Deploy a demo before running it:

```sh
mobilerun function deploy examples/hello.py
mobilerun function run hello --input '{"name":"Ada"}'
```

Pure functions need no device. For device functions, the resolver selects ready
subscription devices first, then already-running pay-as-you-go devices. It never
creates or starts a device. Pass `--device ID` to select one explicitly.

`Cron("0 9 * * *", input={"query": "coffee"})` supplies scheduled inputs.
`await fn.start(...)` requires a deployed ready version and waits for its result.
`await ctx.files.upload(name, data)` attaches a file to the cloud run.

## Migrating legacy scripts

Use `ctx.operator.do(ctx.device, ...)` instead of `ctx.tasks`, and
`ctx.extension(CloudMailbox)` instead of `ctx.mailbox`. There is no `binding()`.

Deploy `shopping_app.py` before invoking its functions from Python:

```python
from shopping_app import search, summarize

result = await search.start(product="coffee")
summary = await summarize.start(product="coffee", price=result.get("answer") or "unavailable")
```

The cloud credentials
examples need existing vault entries. Replace the webhook endpoint placeholder
with an endpoint you own before deploying the schedule. Delivery depends on the
backend's emit-webhook setting; only successful outputs are sent.
The credential examples create and close the vault inside the function because
`CloudCredentials()` resolves authentication immediately. They pass it to a
cloud operator explicitly because the vault is created at run time, after the
runner's operator has been constructed. In `multi_extension.py`, mailbox and number are
accessed directly; they are not cloud-native agent tools. The runner closes
the declared extensions. Screenshots and device observations can contain sensitive data;
avoid returning them without review.

## Examples and costs

All files can be inspected with `python -m mobilerun_functions inspect examples/<file>.py`.
`shopping_app.py` inspects its default `search` entry; deploy can select other entries.

- `hello.py`, `typed_io.py`: offline input/output examples.
- `open_app.py`, `device_read_screen.py`, `screenshot.py`: device examples; cloud devices may incur charges. Screen data may contain secrets.
- `agent_task.py`, `tasks_step.py`, `shopping_app.py`, `with_extension.py`, `login_credential.py`: cloud agent tasks consume LLM credits; cloud devices may incur charges. Login needs an existing vault credential.
- `signup_mailbox.py`, `many_accounts.py`: creating mailboxes may incur charges. The latter accesses two named extensions directly; hosted inspection currently reports only one mailbox requirement.
- `multi_extension.py`: creating a mailbox and phone number may incur charges; the agent consumes LLM credits.
