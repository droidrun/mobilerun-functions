# mobilerun-functions

Python package for writing Mobilerun routine scripts. A script has one typed entry point that
receives a validated input model and a `Context` with what the platform provides, and returns
an output model. The package also ships the `inspect` and `run` commands the platform uses to
read a script's schema and to execute it.

Requires Python 3.11 to 3.13 and `pydantic>=2.11` (instances are re-validated by field name,
which needs `by_name` validation from pydantic 2.11).

## Install

```sh
pip install mobilerun-functions
```

For device control add the extra: `pip install "mobilerun-functions[device]"`. For `ctx.ai.openai()` add `[ai]` (`openai>=3,<4`).

## Hello

Create a working script and inspect its contract:

```sh
python -m mobilerun_functions new hello.py
python -m mobilerun_functions inspect hello.py
printf '{"name":"Ada"}\n' > in.json
python -m mobilerun_functions run hello.py --input-file in.json --result-file out.json
cat out.json
# {"ok":true,"outcome":"succeeded","result":{"message":"Hello, Ada!"},"input":{"name":"Ada","greeting":"Hello"}}
```

A script is one Python file with this shape (the starter also has a `greeting` input):

```python
from pydantic import BaseModel
from mobilerun_functions import Context, script


class Input(BaseModel):
    name: str = "world"  # defaults are allowed


class Output(BaseModel):
    message: str


@script
def main(input: Input, ctx: Context) -> Output:
    ctx.log.info("greeting")  # a log line on stderr; `print(...)` works too
    return Output(message=f"Hello, {input.name}!")
```

- **Import.** `script` and `Context` come from `mobilerun_functions`, nothing else
  (`from mobilerun import script` does not exist).
- **Entry point.** Mark exactly one function with the bare decorator `@script`. It may be `def`
  or `async def`, takes `input` (a pydantic model) and, optionally, `ctx: Context`.
- **Input.** The `Input` model is the input schema; fields with defaults are optional. `run`
  fills the defaults in and reports the input the function received as `input` in the envelope.
- **Return type.** One of `Output` (a pydantic model), `Output | None`, `None`, or
  `Dataset[Item]` (see Datasets). Anything else is rejected with `entry_point_invalid`.
  A required `Output` returning `None` fails with `output_invalid`; annotate `Output | None`
  when `None` is intentional. Missing return annotations assume no output and produce an
  `inspect` warning.
- **Logging.** `ctx.log.info(...)` writes a line to stderr. `print(...)` works too: `run` leaves
  it on stdout (the result goes to the result file), and `inspect` moves it to stderr so stdout
  holds only its JSON document.
- **Time limit.** The platform sets it; the script does not.
- **Starter.** `python -m mobilerun_functions new hello.py` writes a working script in this shape.

When a script is not set up this way, `inspect` reports what is wrong with a line number and a
repair hint (see below).

Helper modules next to the script are not importable: use one file per script.

## Test a script

The decorator returns the original function, so call it directly in a test:

```python
from hello import Input, main
from mobilerun_functions import Context, RunInfo, State


def test_greeting() -> None:
    ctx = Context(RunInfo(), state=State(previous={"count": 1}, previous_schema=1))
    output = main(Input(name="Ada"), ctx)
    assert output.message == "Hello, Ada!"
    ctx.state.save({"count": 2})
    assert ctx.state.saved is not None
    assert ctx.state.saved.data == {"count": 2}
```

Direct calls keep the function's signature for type checkers. Use `await main(...)` for async
scripts. Direct calls do not run the CLI's input/output validation or size checks.

### Fake adapters

Every member a script declares in its `Ctx` is a port that the runner fills with the local or
the cloud adapter. A test fills it with a fake instead, with no network, device or credentials.
`mobilerun_functions.testing` has a fake for the non-device ports and works after a bare
`pip install mobilerun-functions` (no extras): `FakeMailbox` (returns the queued `codes`),
`FakeProxy`, `FakeCredentials` (entries per package
and name; `list()` shows field names without values and `type_field` records
`(package, name, field)` in `typed`, never the value), `FakeTasks` (returns a configured result,
validates `output` into the model a call asks for, records `calls`) and `FakeAI` (placeholder
`base_url` and `api_key`; `openai()` needs the `openai` package). Any object with the interface's
methods works too.

The device is `mobilerun_core.AsyncDevice`, so there is no Functions fake for it. Use the
standard library's `AsyncMock(spec=AsyncDevice)`, set `device_id` (a spec'd mock does not
supply one, and `Tasks` and `Credentials` read it), and give each method the result your script
needs, with the real `Observation`, `Element` and `InstalledApp` values of mobilerun-core.
Importing `AsyncDevice` needs `mobilerun-functions[device]`. Give the ports to the `Context`
for a direct call:

```python
import asyncio
from unittest.mock import AsyncMock

from mobilerun_core import AsyncDevice

from mobilerun_functions import RunInfo
from mobilerun_functions.testing import FakeMailbox

from signup import Ctx, Input, main  # a script with `device: AsyncDevice` and `mailbox: Mailbox`


def test_signup_types_the_code() -> None:
    device = AsyncMock(spec=AsyncDevice)
    ctx = Ctx(RunInfo(), device=device, mailbox=FakeMailbox(codes=["123456"]))
    asyncio.run(main(Input(), ctx))
    device.type.assert_awaited_once_with("123456")
```

or run the script file through the runner (input and output validation included) and read the
result envelope:

```python
from unittest.mock import AsyncMock

from mobilerun_core import AsyncDevice

from mobilerun_functions.testing import FakeMailbox, run_script

envelope = run_script(
    "signup.py",
    {"name": "Ada"},
    device=AsyncMock(spec=AsyncDevice),
    mailbox=FakeMailbox(codes=["123456"]),
)
assert envelope["ok"] is True
```

A script that uses every port runs the same way, with only the adapters swapped:

```python
from unittest.mock import AsyncMock

from mobilerun_core import AsyncDevice

from mobilerun_functions.testing import (
    FakeAI,
    FakeCredentials,
    FakeMailbox,
    FakeProxy,
    FakeTasks,
    run_script,
)

device, credentials, tasks = (
    AsyncMock(spec=AsyncDevice),
    FakeCredentials({"com.example.app": {"login": {"user": "ada", "password": "s3cret"}}}),
    FakeTasks(answer="signed in", output={"confirmed": True}),
)
envelope = run_script(
    "signup.py",
    {"name": "Ada"},
    device=device,
    credentials=credentials,
    mailbox=FakeMailbox(codes=["123456"]),
    proxy=FakeProxy({"connected": True}),
    tasks=tasks,
    ai=FakeAI(),
)
assert envelope["ok"] is True
assert credentials.typed == [("com.example.app", "login", "password")]
assert tasks.calls[0]["task"] == "Check the confirmation"
```

A name that is not a binding of the script raises `TypeError` (`Context`) or `RunnerFault`
(`run_script`). Bindings you leave out are resolved as in a normal run, so pass every binding
the script declares to stay offline.

## State between runs

Pass `--state-file PATH` to enable saving. A missing file or JSON `null` means no previous
state. The file can contain the envelope's `state` object as-is:
`{"meta":{"schema":1},"data":{"count":1}}`. The platform's
`{"version":7,"meta":{"schema":1},"data":{"count":1}}` format is also accepted.
`run` reads this file; it writes the new snapshot into the result envelope, not back to the file.
Saving without the flag raises `NotAvailableError` and tells you to pass it.

Save this as `counter.py`:

```python
from pydantic import BaseModel
from mobilerun_functions import Context, script


class Input(BaseModel):
    pass


class Saved(BaseModel):
    count: int = 0


@script
def main(input: Input, ctx: Context) -> Saved:
    previous = Saved.model_validate(ctx.state.previous) if ctx.state.previous is not None else Saved()
    current = Saved(count=previous.count + 1)
    ctx.state.save(current, schema=1)
    return current
```

In a fresh directory (with no `state.json`), run it twice:

```sh
printf '{}\n' > in.json
for attempt in 1 2; do
  python -m mobilerun_functions run counter.py --input-file in.json --result-file out.json \
    --state-file state.json --attempt "$attempt"
  python -c 'import json; d=json.load(open("out.json")); print(d["result"]); json.dump(d["state"],open("state.json","w"))'
done
# {'count': 1}
# {'count': 2}
```

`state.previous` is a JSON value; narrow it with `Saved.model_validate(...)`, as above.
`state.previous_schema` is the schema number used by the previous save, or `None` without one.
Use it to migrate changed shapes. The last `save` wins; state is emitted only after success.

## Datasets

Return `Dataset[Item]` for a list the platform can diff between runs. Mark the field that
identifies an item with `key_field()` (a `Field(...)` that accepts the usual arguments); exactly
one field must carry it, and it must serialise to a string or an integer (`str`, `int`, `UUID`,
...; not `float`, `bool` or a list). The package does not check that keys are unique.
`Dataset` has only `items`: report an incomplete list with `ctx.partial(reason)`.

A long run should not lose what it found, so `run --dataset-file PATH` creates (and truncates)
a JSON Lines file and `ctx.dataset.push(item)` appends one validated item to it at once.
`push` is available when the entry point returns `Dataset[Item]` (or `Dataset[Item] | None`).
Without `--dataset-file`, validated items are buffered in memory with the same byte accounting
(one JSON line per item). For any other return type, `push` raises `NotAvailableError`. An
item is an `Item` or data valid for `Item`; a bad one raises `DatasetItemInvalidError`
(`output_invalid`). A line that would take the file over 524288 bytes raises
`DatasetTooLargeError` (`dataset_too_large`, exit 1); the lines before stay, and a script may
catch the error and call `ctx.partial`.

With `--dataset-file`, items the entry point returns are appended after the pushed ones and
`result` is `null`; every envelope carries `"dataset": {"items": N, "bytes": B}` for the lines
this run wrote. Without it, `result` holds `{"items": [...]}` with pushed items first,
then returned items. Returning `None` for `Dataset[Item]` publishes the pushed items,
including an empty dataset when nothing was pushed. This also applies to `Dataset[Item] | None`.
Static checking accepts models and dictionaries for `push`; the precise `Item` shape is checked
at runtime. For direct tests, pass `DatasetSink(item_type=Item)` from `mobilerun_functions.dataset`
to `Context(..., dataset=...)`.

Instead of pushing, return the items together:

```python
@script
def main(input: Input, ctx: Context) -> Dataset[Product]:
    return Dataset(items=[Product(sku="a", name="Apple", unit_price=1.0),
                          Product(sku="b", name="Banana", unit_price=2.0)])
```

### Dataset example

```python
from datetime import date

from pydantic import BaseModel, Field
from mobilerun_functions import Context, Dataset, ScriptError, key_field, script


class Input(BaseModel):
    query: str
    since: date  # a `format: date` input; the script receives a `date`
    max_pages: int = 3


class Product(BaseModel):
    sku: str = key_field()  # the field that identifies an item between runs
    name: str
    unit_price: float = Field(serialization_alias="unitPrice")


@script
async def main(input: Input, ctx: Context) -> Dataset[Product] | None:
    if input.max_pages < 1:
        raise ScriptError("bad_pages", "max_pages must be at least 1")
    ctx.log.info(f"searching {input.query}")
    for page in range(1, input.max_pages + 1):
        try:
            rows = await fetch_page(input.query, page)  # your code
        except TimeoutError:
            ctx.partial(f"page {page} timed out")
            break
        for row in rows:
            ctx.dataset.push(Product(sku=row["sku"], name=row["name"], unit_price=row["price"]))
    # nothing to return: every item was pushed
```

`def` works the same way as `async def`, and `ctx` may be left out of the signature. Return a
`Dataset[Item]` for a list the platform can diff, call `ctx.partial("reason")` to mark a
partial result, and use `ctx.state` to carry data to the next run.

## Context reference

### Bindings contract (0.2.0)

Declare what the function needs using interface types in a `Context` subclass. The runner
provides implementations before `main`; the function file stays the same locally and in the
cloud. The device is mobilerun-core's own `AsyncDevice`, returned unchanged: import it from
`mobilerun_core` and see that package for every method and result type. `Credentials`,
`Mailbox`, `Proxy`, `Tasks`, and `AI` are structural Python Protocols. A script that declares a
device needs an `async def` entry point; `inspect` and `run` refuse a synchronous one.

```python
from mobilerun_core import AsyncDevice
from pydantic import BaseModel
from mobilerun_functions import Context, Credentials, AI, Mailbox, Proxy, Tasks, binding, script

class Input(BaseModel):
    package: str = "com.example.app"

class Ctx(Context):
    device: AsyncDevice
    account: Credentials = binding(package="com.example.app")
    email: Mailbox = binding(label="signup")
    proxy: Proxy
    tasks: Tasks
    ai: AI

@script
async def main(input: Input, ctx: Ctx) -> None:
    await ctx.tasks.run("Focus the password field", device=ctx.device, max_steps=5)
    await ctx.account.type_field(ctx.device, "password")
```

`ctx.device` is the connected `AsyncDevice` of the run's existing device, connected on the
runner's event loop with core's defaults (no humanization) and closed when the run ends,
including after an error or cancellation. Observe the screen with `observe()`, which returns a
typed `Observation` whose optional values stay `None` when the device does not report them:

```python
observation = await ctx.device.observe(screenshot=False)
matches = observation.find_nodes(text="Continue")
if matches:
    await ctx.device.tap_element(matches[0])
image = await ctx.device.screenshot_bytes()
await ctx.device.type("hello")
apps = await ctx.device.list_apps()  # InstalledApp: app.identity.app_id, app.name
```

Which operations a device supports, and every error, is decided by mobilerun-core; Functions
only selects the run's device, connects it and closes it.

#### Gated Core actions in Functions

Core asks an approval gate before some device actions. Functions gives every factory it builds
one fixed gate: `tap_element` is approved; install and uninstall, `stop_app(clear_data=True)`,
`delete_file`, setting or clearing the proxy, location, locale and timezone changes, and Portal
maintenance are refused with mobilerun-core's `HitlDenied` before any request reaches the
device. There is no option to widen the gate.

Install `mobilerun-functions[device]` for cloud resources; add `[local]` for local device
backends. `AsyncDevice`, `Proxy` and `Tasks` need no default, or `binding()`; they accept no
options. `Mailbox` accepts `binding(label="...")` (see below). Credentials require
`binding(package="...")`; without it `inspect` fails. Each credentials binding is bound to its
package, and several bindings may declare distinct packages. A `Proxy` binding requires an
`AsyncDevice` binding, as `Tasks` does. `binding(package=...)` belongs to `Credentials` and
`binding(label=...)` to `Mailbox`; every other combination is refused by `inspect`. The Input
model stays pure business input: a field named `mailbox_id` in your Input is an ordinary
business field and is not read, and `binding(input=...)` is refused. At most one of each other
interface is allowed. When `Mailbox` declares a label, the `inspect` document's `requires`
also carries it as `mailboxLabel`.
A concrete implementation, other field type, or concrete instance in `Ctx` fails `inspect` with
“the implementation belongs in the local configuration”. Any other `mobilerun_core` type
(`Device`, `AsyncCloudDevice`, `AsyncDevice | None`) fails with “declare the device as
mobilerun_core.AsyncDevice”.

`inspect` always emits `requires`, including for legacy scripts and scripts without `ctx`:

```json
{"device": true, "credentials": ["com.example.app"], "mailbox": true, "proxy": true, "tasks": true, "ai": true}
```

A `Mailbox` binding reports `"mailbox": true` whether or not it declares a label; the label is
not part of `requires`.

Packages are sorted and unique. Legacy scripts and scripts without `ctx` get all false and
an empty credentials list. The platform can use this declaration for admission.

The runner captures `MOBILERUN_FUNCTIONS_ENV=cloud` before importing the function. This
platform signal selects cloud bindings even when local device flags are present. Outside the
platform, local device flags select the existing backends and credentials come from
`--credentials-file PATH`. `--cloud` forces every binding to the cloud with your own API key.
The base URL comes from `MOBILERUN_BASE_URL`, then `MOBILERUN_API_BASE_URL`; `--cloud`
and local mailbox/proxy access default it to `https://api.mobilerun.ai/v1`. Keys come from
`MOBILERUN_API_KEY`, then `MOBILERUN_CLOUD_API_KEY`. These connection choices cannot be changed by the function's module.
A binding that cannot be resolved fails the run before `main` with `NotAvailableError` in the
usual failure envelope.

```sh
# Local device and file credentials
python -m mobilerun_functions run function.py --input-file in.json --result-file out.json \
  --device-target local --device-id emulator-5554 --credentials-file credentials.yaml

# Mailbox-only function, with MOBILERUN_API_KEY already set in the environment
python -m mobilerun_functions run mailbox_only.py --input-file in.json --result-file out.json

# Same file, cloud resources with your own key already set in the environment
python -m mobilerun_functions run function.py --input-file in.json --result-file out.json \
  --cloud --device-id YOUR_EXISTING_DEVICE_ID

# Your mailbox and the proxy of an existing cloud device
python -m mobilerun_functions run function.py --input-file in.json --result-file out.json \
  --cloud --device-id DEVICE_UUID
```

The credentials file uses the framework's YAML format, package → name → fields. A flat
`name: value` entry has the field `password` and binds to the declared package. Use `chmod 600`:
files readable or writable by group or others are refused.

```yaml
com.example.app:
  work:
    username: example
    password: example-only
another_account: example-only
```

`credentials.list()` returns only package, name, and field names of the bound package.
`credentials.type_field(device, field, *, name=None)` types directly into a focused field
and returns no secret value; the package is the one declared with `binding(package=...)`.
It accepts only the run's own bound device. It observes the screen and refuses to type unless
the bound package is the foreground app, as reported by `Observation.phone_state.package_name`;
an unknown foreground app, the system UI, or a package that differs is refused. It then types
through mobilerun-core's protected input (`type_secret`), which checks again, on a fresh read of
the screen, that an editable field is focused and types without humanization. When the device or
its backend cannot confirm a focused field (for example a legacy tree), the call is refused; there
is no fallback to plain typing. The check of the package and core's focus check are two successive
reads, so the foreground can still change between them. These guards stop a trusted script from
typing into the wrong app or field when the device's screen is hostile; they do not protect a
secret from the script itself. The typing call
raises the SDK loggers to at least `INFO`, so `MOBILERUN_LOG=debug` never writes the value. A flat `name: value` entry of a local credentials file binds to the
declared package. In the cloud, only the declared packages are read (one request per
package); other packages' values never enter the run. The runtime reads only the declared
credential packages; your function's own code can use whatever its run key allows. Function
code holding a full run key can call any API that key allows, including the device proxy
endpoint; the runtime itself never changes a device's proxy. Driver failures while typing
credentials are reported without the value. Never put credential values in input JSON or log
them.

The context carries capabilities, never run data: only the device comes from the run
(`--device-id`); every other binding finds its resource from its declaration through the same
SDK, locally with your API key and in the cloud with the run's key.

`Mailbox` is the mailbox you own. With `binding(label="signup")` it is the one whose label is
exactly `signup` (case-sensitive); without a label it is your only mailbox. The runtime lists
your mailboxes page by page and never guesses: no match, or several matches, or a missing label
when you own several mailboxes, fails before `main` with a `NotAvailableError` that names the
label, for example `ctx.email no mailbox labelled "signup"`. Access always uses the cloud SDK,
also for a local device, and needs `MOBILERUN_API_KEY` (or its legacy name); the base URL
defaults as above. `address` is the resolved address;
`await mailbox.wait_for_code(sender=None, timeout=60, after=None)` polls for an OTP while
preserving leading zeros. Only a code received after the wait began (UTC), or after `after`
when you pass it, is returned. No code yet (204) keeps polling; an unknown mailbox (404), a
conflict (409) or an auth error fails at once, and `timeout` raises `TimeoutError`. Adapter
I/O of a synchronous `main` (one without a device) runs on the runner's event loop, so
`asyncio.run(ctx.email.wait_for_code())` is safe there.

`Proxy` is the proxy of the run's device: `await proxy.status()` reads
`GET /devices/{id}/proxy`. It needs an `AsyncDevice` binding on a cloud device (`--cloud` or
`--device-target cloud`) and never connects or changes a proxy. No resource is bought,
created, or deleted during resolution.

Declaring `ai: AI` (`binding()` only, at most one) gives an OpenAI-compatible client for the
platform AI: `ctx.ai.base_url` (the API base URL plus `/ai`, for example `https://api.mobilerun.ai/v1/ai`), `ctx.ai.api_key` (a bearer for that base URL
only) and `ctx.ai.openai()`, a new `openai.AsyncOpenAI` for it (needs `mobilerun-functions[ai]`,
else `NotAvailableError("ai", "install mobilerun-functions[ai]")`). `ai` is the one binding
that is cloud in both modes: it always calls the Mobilerun gateway, with your own key locally
(`MOBILERUN_API_KEY`, base URL defaulting as above) and with the platform's run credentials in
the cloud, where `api_key` is only a placeholder. Resolution makes no network call. Scoped
API keys are refused by the gateway, and usage is billed to the run's organization, not to
the function author. A missing key fails the run before `main`.

```python
client = ctx.ai.openai()
reply = await client.chat.completions.create(
    model="openai/gpt-4o", messages=[{"role": "user", "content": "Hello"}],
)
```

The device is core's `AsyncDevice`; its methods, arguments and results are documented in the
[mobilerun-core README and API docs](https://pypi.org/project/mobilerun-core/) (for example `observe`, `tap_element`, `swipe` with `ms`, `screenshot_bytes`,
`type`, `key`, `start_app`, `list_apps`, `push_file`, `pull_file`).

Declaring `tasks: Tasks` provides `await ctx.tasks.run(task, device=ctx.device, output=Model,
max_steps=..., timeout=...)`. It runs a natural-language task on the context's device, spends
normal task usage, and buys nothing. `device` must be the context's `AsyncDevice`; any other object
raises `NotAvailableError("tasks", "device is not the run's device")` before a call is made.
`timeout` is in seconds (default 1800). The result is an `ExecutionResult[T]` (success, answer,
typed output, steps, task_id, trajectory_path, device); an output that does not match `Model`
sets `success` to false.

```python
class Login(BaseModel):
    logged_in: bool

result = await ctx.tasks.run("Check whether the user is logged in", device=ctx.device, output=Login)
if not result.success or result.output is None:
    ctx.log.warning("Could not determine the login state")
```

In the platform the task goes through the run's own task routes, which hand the run's device
lease to the task and take it back when the task ends. Refusals surface as
`NotAvailableError("tasks", code)` with the code `device_lease_not_held`, `tasks_not_declared`,
`run_not_active` or `device_not_in_run`. With `--cloud` the public tasks API is used with your
own key. Local execution without `--cloud` fails before `main` with
`NotAvailableError("tasks", "needs --cloud")`. See `examples/bindings.py` for a full declaration.

No ctx method buys, creates, or deletes resources. Tasks consume usage like any task.

### Files and artifacts

`ctx.files` and `ctx.artifacts` need no declaration in your `Ctx`. A **File** is a stored
object; creating one does not make it part of the run's result. An **artifact** is the run's
reference to a File, and the run's result lists exactly the artifacts you
add. (This is not the routine step `files.upload`, which stores an agent file.)

```python
from pydantic import BaseModel
from mobilerun_functions import Context, script

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

class Input(BaseModel):
    customers: list[str]

class Output(BaseModel):
    file_id: str

def build_workbook(customers: list[str]) -> bytes:
    ...  # your code (openpyxl, xlsxwriter, ...): returns the .xlsx bytes

@script
async def main(input: Input, ctx: Context) -> Output:
    file = await ctx.files.upload("kunden.xlsx", XLSX_MIME, build_workbook(input.customers))
    ref = await ctx.artifacts.add(file)  # or ctx.artifacts.add(file_id) for an existing File
    return Output(file_id=ref.file_id)
```

- `await ctx.files.upload(name, mime_type, data, *, idempotency_key=None) -> File` creates a
  File of the run, stores `data` (`bytes`, or a seekable binary file that is streamed in
  1 MiB chunks) at the address the platform signs, confirms it and returns the `File`
  (`id`, `filename`, `mime_type`, `size_bytes`, `status`, `expires_at`, ...) exactly as the
  platform describes it. Without a key every call makes a new File. If storing the bytes
  fails, `FileUploadError` carries its `idempotency_key`: call `upload` again with that key
  and the same details to finish the same File; a file you passed is put back where it
  started, so the same handle works again, and bytes the platform already holds are not sent twice.
- `await ctx.artifacts.add(file_or_id) -> ArtifactRef` registers an existing
  File, one this run uploaded or any other File of the run's owner that the platform allows.
  The platform sets the kind from the File and `ArtifactRef.kind` returns it; you do not
  name it. (Local runs have no platform and report `output`.) Adding the same File again
  returns the same artifact. The File is not changed.
- The SDK checks nothing about size, type, quota or eligibility: the platform decides and its
  error code arrives as a typed exception, all subclasses of `RunOutputError` with `.code`,
  `.message`, `.status_code` and `.retry_after_seconds`, for example `RunNotActiveError`,
  `RunFilesLimitReachedError`, `StorageLimitReachedError`, `ArtifactFileNotFoundError`,
  `ArtifactFileExpiredError`, `ArtifactFileNotEligibleError` and `ArtifactLimitReachedError`.
  A code without its own class raises `RunOutputError`.
- A key the run's version provides itself needs the `file` permissions `create` (upload) and
  `share` (add), or the platform answers 403.
- The run's key never goes to the storage address, and redirects from it are not followed.

Outside a hosted run (`run` without the platform, also with `--cloud`) nothing reaches the
platform. `ctx.files` and `ctx.artifacts` are local sinks that record what the script does:
`ctx.files.uploads` holds each `RecordedUpload(file, data, path)` and `ctx.artifacts.added`
the `ArtifactRef`s. Their File ids are `local-1`, `local-2`, ... and never look like platform
ids; `ctx.artifacts.add` records any id you give it without checking it. `--files-dir DIR`
also writes each upload to `DIR/<id>-<name>` (the folder must exist). A `Context(RunInfo())`
you build in your own tests has the same sinks.

### Legacy Context


| Member | Behaviour |
| --- | --- |
| `run.run_id` / `run.attempt` | Run identifier (`"local"`) and attempt number (`1`). |
| `run.mode` | `live` (default), `dry_run`, or `verification`; the script decides how to handle it. |
| `run.deadline` | Optional datetime, informational; the platform enforces the deadline. |
| `run.device_id` | Optional device identifier. |
| `run.device_target` | `cloud` (default) or `local`. |
| `run.device_platform` | Optional local device platform: `android` or `ios`. |
| `run.device_url` | Optional local Portal HTTP URL. |
| `log.info` / `log.warning` / `log.error` | One line on stderr per call. |
| `log.status` | Replaces the file named by `MOBILERUN_FUNCTIONS_STATUS_FILE`; no-op if unset, best effort. |
| `state.previous` / `state.previous_schema` | Prior saved JSON data and its schema number, or `None`. |
| `state.save(data, schema=1)` | Copies a JSON value or model; requires `--state-file` in CLI runs. |
| `dataset.push(item)` | Validates and emits an item for a dataset entry point; buffers without a file. |
| `partial(reason)` | Marks a successful run incomplete; the last reason wins. |
| `files.upload(name, mime_type, data)` / `artifacts.add(file_or_id)` | Create a File of the run and register an artifact; see Files and artifacts. |
| `credentials` / `ai` | Legacy stubs raise `NotAvailableError`; declare `credentials` or `ai` in your `Ctx` to get the binding. |

### Control the device

Declare `device: AsyncDevice` in your `Ctx` (see the bindings contract above). The device is an
optional dependency: install `mobilerun-functions[device]`. A run without a device, without
`mobilerun-core`, or without the platform's environment raises `NotAvailableError` before `main`
is called; scripts never build a client or read the environment. The platform handles the
credentials and sets the API base URL in `MOBILERUN_BASE_URL`; the older
`MOBILERUN_API_BASE_URL` is still read when the new name is unset or empty.

### Run against a local device

To test a script against your own emulator or phone, install the extra
(`pip install "mobilerun-functions[local]"`) and pass the device to `run`:

- `--device-target local|cloud`: where the device lives (default `cloud`, which is the platform's
  behaviour and needs no flag).
- `--device-platform android|ios`: the platform of a device reached by URL.
- `--device-url URL`: the Portal HTTP URL of the device.

```sh
# Android over ADB: the device id is the serial from `adb devices`
python -m mobilerun_functions run script.py --input-file in.json --result-file out.json \
  --device-id emulator-5554 --device-target local

# iOS through its Portal URL
python -m mobilerun_functions run script.py --input-file in.json --result-file out.json \
  --device-target local --device-platform ios --device-url http://192.168.1.20:6643
```

`--device-platform` defaults to `android`; with `--device-url` it uses the Android Portal over HTTP,
without it ADB. `ios` always uses the iOS Portal. A local run never opens a cloud device.

Portal tokens and URLs are read by `mobilerun-core` from its own environment variables
(`MOBILERUN_ANDROID_PORTAL_TOKEN`, `MOBILERUN_IOS_PORTAL_TOKEN`, …); this package never reads or
passes them. The Android Portal needs a token; the iOS one may run without it. A missing serial,
URL or required token raises `NotAvailableError`.

## Commands reference

```sh
# write a starter script (fails if the file exists; the directory must exist)
python -m mobilerun_functions new hello.py

# print the entry point and the input/output JSON Schema (exit 3 if there is no valid entry point)
python -m mobilerun_functions inspect script.py

# validate input, call the entry point, write one result envelope
python -m mobilerun_functions run script.py --input-file in.json --result-file out.json \
    [--state-file state.json] [--dataset-file dataset.jsonl]
```

### `new`

`new PATH` writes a short working script (an `Input` and an `Output` model and a `@script` entry
point) to `PATH` and prints the path. It never overwrites: if `PATH` exists, or its directory is
missing, it prints one line on stderr and exits 64. The starter passes `inspect` as written.

### `inspect`

On success it prints one JSON object on stdout and exits 0:
`{"ok": true, "entrypoint", "async", "inputSchema", "outputSchema", "outputKind", "datasetKey",
"sdkVersion", "requires", "warnings"}`. `outputKind` is `value`, `dataset` or `none`. `datasetKey` is the
serialization name of the item field marked with `key_field()` for a `Dataset[Item]` output, else
`null`. `warnings` is a list of issues (see below). A missing return annotation adds
`return_annotation_missing`: no output is assumed. Annotate the function to make its intent clear.
For datasets, item fields live at `outputSchema.properties.items.items.properties`.
The script runs when it is imported; what it prints goes to stderr, so stdout holds exactly the
JSON document (output written straight to file descriptor 1 is not intercepted).

**What `inspect` reports.** A script that imports and has a valid entry point is accepted; a
script that does not compile is a `syntax_error`. When the import or the entry point fails,
`inspect` also reads the source as Python syntax (it does not run any code) to explain the usual
newcomer mistakes more precisely, with line numbers and every finding at once. Each issue has a
code:

<!-- inspect-codes:start -->
- `syntax_error`: the file does not compile; the issue has the line.
- `import_wrong_module`: `script` (or `Context` from a `mobilerun*` module) is imported from a
  module other than `mobilerun_functions`, for example `from mobilerun import script`.
- `import_missing`: a function is decorated with `@script` but `script` is not imported from
  `mobilerun_functions`.
- `no_entry_point`: no function is marked with `@script`.
- `entry_point_invalid`: two functions are marked with `@script`, or the signature does not fit;
  unresolved annotations such as a missing `Context` import get the repair hint.
- `import_failed`: the script cannot be read or raises while it is imported. A `NameError` for
  `script` or `Context`, or a missing `mobilerun`, `mobilerun_sandbox` or `mobilerun_sdk` module,
  gets the same repair hint as the static checks.
- `schema_unsupported`: a model uses something outside the supported JSON Schema subset, or a
  `Dataset` item model does not have exactly one key field that serialises to a string or an
  integer.
<!-- inspect-codes:end -->

**Failure.** `inspect` exits 3 and prints one JSON document on stdout:

```json
{"ok": false,
 "error": {"code": "import_missing", "message": "...", "line": 9,
           "repair": {"action": "fix_script", "hint": "Add `from mobilerun_functions import ..."}},
 "errors": ["... every issue, in line order, the first one equal to `error` ..."],
 "warnings": []}
```

An issue is `{"code", "message", "line"?, "repair"?}`. `line` is set when the problem has a
place in the script; `repair` is `{"action": "fix_script", "hint"}`, where the hint names the
correct import and a one-line example. `error` is always the first entry of `errors`, so callers
that only read `error.code` and `error.message` keep working. stderr gets one line per error:
`line N: message — hint`.

The schemas are limited to a subset the platform can validate. `pattern`, `patternProperties`,
`prefixItems`, `discriminator` and recursive models are rejected, and so is any `format` outside this list:

`date-time`, `date`, `uuid`, `uri`, `email`

That covers `datetime`, `date`, `UUID`, `AnyUrl`/`HttpUrl` and, for `email`, a `str` field with
`Field(json_schema_extra={"format": "email"})`. `run` still validates the input with the
Pydantic model, so a `datetime` field receives a parsed value.

### `run`

`run PATH --input-file PATH --result-file PATH` validates the same contract as `inspect`
before reading input. Contract violations exit 3, write nothing to stdout and
print one line per issue on stderr in the same format as `inspect`, and write no result file.

An exception raised while importing the script instead makes `run` write an error envelope
and exit 1 (`script_error` for an unexpected exception). `inspect` reports the same unexpected
exception as `import_failed` and exits 3.

| Flag | Meaning / default |
| --- | --- |
| `--input-file` | Required input JSON file. |
| `--result-file` | Required envelope output path (written atomically). |
| `--state-file` | Prior state file, may not exist on the first run. |
| `--dataset-file` | Incremental JSON Lines output (truncated at start). |
| `--files-dir` | Existing folder that receives `ctx.files` uploads of a local run. |
| `--run-id` | Run identifier; `local`. |
| `--attempt` | Attempt number; `1`. |
| `--mode` | `live`, `dry_run`, `verification`; `live`. |
| `--deadline` | ISO datetime, informational; absent by default. |
| `--credentials-file` | Private local credentials YAML file. |
| `--cloud` | Resolve bindings in the cloud with your API key. |
| `--device-id` | Cloud UUID or local ADB serial. |
| `--device-target` | `cloud` (default) or `local`. |
| `--device-platform` | Local `android` (default) or `ios`; only with local target. |
| `--device-url` | Local Portal HTTP URL; only with local target. |

Every failed run with exit 1 or 2 writes one summary line `error CODE: MESSAGE` to stderr,
including field paths and error types for validation failures. The result file remains the
machine-readable source of the full envelope.

## Platform contract

Exit codes: `0` success; `1` the run failed (error envelope); `2` invalid input; `3` no valid
entry point (no result file); `64` runner fault such as bad flags or an unreadable file (no
result file). The envelope is
`{"ok": true, "outcome": "succeeded" | "partial", "result": ...}` (a partial one also has
`partialReason`; with `ctx.state.save` it has `state`) or
`{"ok": false, "error": {"code", "message", "retryable", "details"?}}`.
Validation `error.details` lists field paths and error types
only (`{"path": "items.0.name", "message": "string_type"}`), never input values.

Both envelopes also carry `"input"`: the input the entry point received, after validation and
defaults (`model_dump(mode="json", by_alias=True)` of the `Input` model, so a field left out of
the input file shows its default, and keys are the names `inputSchema` lists). It is there
whenever the input validated: also for a failed or cancelled run, never for `input_invalid` and
never when there is no result file. It can contain the values the platform passed in.
`input` is omitted when it is larger than 64 KiB or not representable as JSON; the run itself is
not affected.

Result keys are the serialization names of the output model (`serialization_alias`, or `alias`),
exactly the property names `outputSchema` lists.

**Error codes.** A script raises `ScriptError(code, message, retryable=False)`. The code must
match `^[a-z][a-z0-9_]{0,63}$` and must not be one of the codes the runner uses itself;
otherwise the envelope code is `script_error` (message and `retryable` are kept). The check
happens when the envelope is built and writes a warning to stderr for an invalid or reserved code.

<!-- reserved-codes:start -->
Reserved codes: `script_error` (an unexpected exception), `input_invalid` (exit 2; field paths
and error types only), `output_invalid` (the return value or a pushed item does not match its
model), `result_too_large`, `state_too_large`, `dataset_too_large`, `cancelled` (SIGTERM).
<!-- reserved-codes:end -->

`script_error` messages contain `str(exc)` and may include input values. The platform scrubs
them; this package does not.

**Limits.**

- `error.message` and `partialReason` are cut to 500 characters (`ERROR_MESSAGE_MAX_CHARS`).
- `result` for value outputs: 524288 bytes of compact JSON (`RESULT_MAX_BYTES`).
- `state`: 524288 bytes (`STATE_MAX_BYTES`).
- dataset (buffer or file): 524288 bytes (`DATASET_MAX_BYTES`).

### Cancellation

On SIGTERM, `run` stops the entry point (sync or async) and the outcome is `cancelled`, even if
the script swallows the interruption or fails while cleaning up. It writes
`{"ok": false, "error": {"code": "cancelled", "message": "terminated by signal", "retryable":
false}}` (plus the `dataset` counts when a dataset file is in use) and exits 1. Lines already
pushed stay on disk; the file only ever holds complete lines, also after an interrupted write.
`push` is safe to call from several threads. The deadline is informational; the platform
enforces it. Resource bindings apply their own OTP and task timeouts; the runner itself has no deadline retry logic.

## Development

Develop with `uv sync --frozen && uv run ruff check && uv run pytest`.
