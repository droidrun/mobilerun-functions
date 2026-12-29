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

`mobilerun-core` is a base dependency: it provides the domains below. For device control add the
extra: `pip install "mobilerun-functions[device]"`. For `ctx.ai.openai()` add `[ai]` (`openai>=3,<4`).

### Domains

Functions runs on mobilerun-core's domain layer and re-exports it, so a script imports
everything from `mobilerun_functions`, for example
`from mobilerun_functions import Device, Mailbox, Credentials, Tasks, Context, script`.
`Device`, `Mailbox`, `Mailboxes`, `Credential`, `Credentials` and `Tasks`
are the core interfaces. In the cloud, resources are SDK objects; metadata lives in `.info`.
`mobilerun_functions.testing` exports core's fakes unchanged. Functions binds resolved resources
to the runner's event loop and enforces each credential slot's declared package.
Collections asynchronously iterate handles. Use `ref(resource)` for the owner's cloud ID:
an SDK credential's `.id` is its name within its package, while `ref(credential).id` is its UUID.
Local file credentials have exact `package/name` IDs and cannot be referenced for cloud tasks.

Only `mobilerun_functions` and `mobilerun_functions.testing` are public import paths.
`mobilerun_functions._internal` is private and may change without notice.

## Examples

Run these scripts from the repository root. Start with `hello.py`; each file's docstring
has its `inspect` and `run` commands. Create `in.json` containing `{}` to use the defaults.
The screen-reading example needs an existing cloud device, `MOBILERUN_API_KEY`, and the `[device]`
extra. The create example provisions its own cloud phone.
Local devices use `--device-target local` with the `[local]` extra; AI needs `[ai]`.
Mailbox examples need `[device]` for the cloud adapter, an API key, and existing mailboxes.
The `run` command needs `--cloud` for tasks. Resource resolution never buys a device or mailbox.

| Example | What it shows | Bindings file |
| --- | --- | --- |
| [hello.py](examples/hello.py) | Input → output; no context or bindings | None |
| [device_read_screen.py](examples/device_read_screen.py) | Open an app and read screen text | None |
| [create_device.py](examples/create_device.py) | Create a cloud phone, read its screen and terminate it | None |
| [ai_classify.py](examples/ai_classify.py) | AI classification; no device | None |
| [tasks_step.py](examples/tasks_step.py) | One declared agent step with typed output | None |
| [login_credential.py](examples/login_credential.py) | Type username and password per field | [login_credential.yaml](examples/bindings/login_credential.yaml) |
| [signup_mailbox.py](examples/signup_mailbox.py) | Address and code-arrival status; no code in output | [signup_mailbox.yaml](examples/bindings/signup_mailbox.yaml) |
| [phone_number.py](examples/phone_number.py) | Number state and count of recent messages; no text in output | [phone_number.yaml](examples/bindings/phone_number.yaml) |
| [many_accounts.py](examples/many_accounts.py) | Lists of selected credentials and mailboxes | [many_accounts.yaml](examples/bindings/many_accounts.yaml) |
| [list_collections.py](examples/list_collections.py) | List metadata, then choose at runtime | [list_collections.yaml](examples/bindings/list_collections.yaml) |
| [bindings.py](examples/bindings.py) | Combined ports demonstration | [bindings.yaml](examples/bindings/bindings.yaml) |

For examples using local credentials, copy [credentials.example.yaml](examples/credentials.example.yaml)
to a private file before editing it:

```sh
(umask 077; cp examples/credentials.example.yaml examples/credentials.yaml)
```

Keep this private file out of version control. The YAML is package → account name → fields;
only the declared package is visible to each slot. Paths in the bindings files are relative to
those files, so `../credentials.yaml` points to this copy. Replace sample mailbox IDs with
mailboxes you already own. A local credential's ID is `package/name`. To use cloud credentials,
replace `{file: ..., account: com.example.app/work}` with the credential's ID (a UUID from
`[c async for c in ctx.store.list()]`), or `{file: ..., accounts: [...]}` with a list of IDs; omit the local
`store` entry for cloud collections. With `--cloud`, local file references are refused.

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
`mobilerun_functions.testing` provides fakes for non-device ports and works after a bare
`pip install mobilerun-functions` (no extras): `FakeDevice` (core's in-memory device),
`FakeMailbox` (returns the queued `codes`),
`FakeCredential(package, name, fields)` (its `id` is the credential name. It types only
while its package is in the foreground and records `(package, name, field)` in `typed`),
`FakeCredentials([login])` (opens by owner UUID) and `FakeMailboxes(...)` (opens by mailbox ID),
`FakeTasks` (starts a `FakeTask` with the configured status, message and output;
records the keywords passed to `run` in `calls`; callers validate `status.output`) and `FakeAI` (placeholder
`base_url` and `api_key`; `openai()` needs the `openai` package). Any object with the interface's
methods works too.

On a fake credential, `login.info.id` and `ref(login).id` both give the owner UUID.
Import `ref` from `mobilerun_functions` and use `await ctx.store.get(ref(login).id)`
with a fake or cloud credential store.

The device is core's `Device`. Use `FakeDevice.build()` from `mobilerun_functions.testing`
(it records its actions in `calls`), or the standard library's `AsyncMock(spec=Device)`:
set `id` to the run device ID (a spec'd mock does not supply its value, and `Tasks` reads it),
and give
each method the result your script needs, with the real `Observation`, `Element` and
`InstalledApp` values of mobilerun-core. Give the ports to the `Context` for a direct call:

```python
import asyncio
from unittest.mock import AsyncMock

from mobilerun_functions import Device, RunInfo
from mobilerun_functions.testing import FakeMailbox

from signup import Ctx, Input, main  # a script with `device: Device` and `mailbox: Mailbox`


def test_signup_types_the_code() -> None:
    device = AsyncMock(spec=Device)
    device.id = "dev-1"
    ctx = Ctx(RunInfo(), device=device, mailbox=FakeMailbox(codes=["123456"]))
    asyncio.run(main(Input(), ctx))
    device.type.assert_awaited_once_with("123456")
```

or run the script file through the runner (input and output validation included) and read the
result envelope:

```python
from unittest.mock import AsyncMock

from mobilerun_functions import Device
from mobilerun_functions.testing import FakeMailbox, run_script

envelope = run_script(
    "signup.py",
    {"name": "Ada"},
    device=AsyncMock(spec=Device),
    mailbox=FakeMailbox(codes=["123456"]),
)
assert envelope["ok"] is True
```

For a complete offline example with lists of credentials and mailboxes:

```python
from mobilerun_functions.testing import FakeCredential, FakeMailbox, run_script

envelope = run_script(
    "examples/many_accounts.py",
    {},
    accounts=[FakeCredential("com.example.app", "work", ["username", "password"])],
    pool=[FakeMailbox("signup@example.test")],
)
assert envelope["ok"] is True
assert envelope["result"] == {"accounts": ["work"], "addresses": ["signup@example.test"]}
```

`FakeAI` supplies placeholder settings; it does not simulate model responses. Stub its
`openai()` client in tests that call completions.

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
at runtime. For direct tests, pass `DatasetSink(item_type=Item)` from `mobilerun_functions`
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

### Bindings contract

Declare what the function needs using interface types in a `Context` subclass. The runner
provides implementations before `main`; the function file stays the same locally and in the
cloud. The device is mobilerun-core's own `Device`, returned unchanged: import it from
`mobilerun_functions` (the same object as `mobilerun_core.Device`) and see mobilerun-core
for every method and result type.
`Credential`, `Credentials`, `Mailboxes`,
`Mailbox`, `Proxy`, `Tasks`, and `AI` are structural Python Protocols. A script that declares a
device needs an `async def` entry point; `inspect` and `run` refuse a synchronous one.

```python
from pydantic import BaseModel
from mobilerun_functions import (
    AI, Device, Context, Credential, Mailbox, Tasks, binding, script, type_credential, wait_or_stop,
)

class Input(BaseModel):
    package: str = "com.example.app"

class Ctx(Context):
    device: Device
    account: Credential = binding(package="com.example.app")
    email: Mailbox
    tasks: Tasks
    ai: AI

@script
async def main(input: Input, ctx: Ctx) -> None:
    await wait_or_stop(await ctx.tasks.run(
        task="Focus the password field", device_id=ctx.device.id, max_steps=5,
    ))
    await type_credential(ctx.device, ctx.account, "password")
```

`ctx.device` is the connected `Device` of the run's existing device, connected on the
runner's event loop with core's defaults (no humanization) and closed when the run ends,
including after an error or cancellation. Resolution checks device reachability before `main`.
A script can run every action the device supports, including actions that delete data such as
`uninstall_app`, `delete_file`, and `stop_app(clear_data=True)`, subject to the run key's
permissions on the server.
Observe the screen with `observe()`, which returns a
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

Install `mobilerun-functions[device]` for cloud resources; add `[local]` for local device
backends. `Device`, `Proxy` and `Tasks` need no default, or `binding()`; they accept no
options. Declare at most one `Device`, `Devices`, task client and AI client. Only `Tasks` requires
a device. Resource choices are separate from the business input.

#### Create devices

Declare `devices: Devices` in your context and use an `async def` entry point. The binding
works with or without a run device.

```python
from pydantic import BaseModel

from mobilerun_functions import Context, Devices, script


class Input(BaseModel):
    pass


class Ctx(Context):
    devices: Devices


@script
async def main(input: Input, ctx: Ctx) -> None:
    phone = await ctx.devices.create(
        name="worker", device_type="android_cloud_phone", billing="minute"
    )
    try:
        await phone.start_app("com.android.settings")
    finally:
        await ctx.devices.terminate(phone.id)
```

`create` returns a ready Core `Device`. It waits 180 seconds by default and attempts to
delete a device that misses the deadline. The readiness wait starts after the create request
returns, and deletion can take another 10 seconds, so leave room for both within the run's time limit.
Use `body_country` to set its country. Open an account device with `await ctx.devices.get(id)`, or iterate
`ctx.devices.list(**filters)` with `async for`. A created device stays in your account
after the run unless you terminate it. Functions closes the connections opened through
`create` and `get` at the end of the run. A running device costs money until it is
terminated. Subscription devices are managed through subscription cancellation.

Import `ObjectReadyError` from `mobilerun_functions` for readiness failures (see `id`
and `disposed`). Cloud create and terminate requests raise `CloudLifecycleError` on
request failure. `get`, `list` and the metadata read after creation propagate Mobilerun SDK
request errors such as `APIStatusError` and `NotFoundError`, available from
`mobilerun_core.domains.cloud`.
After a lost create response, repeat the same request with the same stable `idempotency_key`
to recover the device, and use a new key for each new device.

For local runs, set `MOBILERUN_API_KEY`. Use a scoped API key to limit what the script can do.
Grant `device` permissions for create, read, control and delete for the example above.
Marketplace functions cannot create devices.

#### Migrating device proxy status

Remove the old `proxy: Proxy` declaration when checking the run device. Replace
`await ctx.proxy.status()` with `await ctx.device.proxy_status()` and read the returned
`ProxyStatus` attributes, for example `(await ctx.device.proxy_status()).connected`.
In tests, configure the device's `proxy_status()` result directly. The hosted
`requires.proxy` field remains `false`. A device grants no account proxy access.

#### Account proxies in local runs

`mobilerun_functions.Proxy` now exports Core's account proxy directly. Replace the
preview name `AccountProxy` with `Proxy`. Its `status` property describes the account
resource. An old proxy declaration without an explicit ID fails before any lookup.

```python
from mobilerun_functions import Context, Proxy

class Ctx(Context):
    route: Proxy
```

Select existing IDs in `--bindings-file`, for example `{"route": "PROXY_ID"}`. Use a list
of IDs for `list[Proxy]`. For account-wide access, declare `Proxies` without a file entry
and use `list()` with `async for` or `await get(id)`. These reads use your local API key,
including with `--cloud`. Proxy declarations are local-only and omitted from hosted slots.
`inspect` emits a `local_only_binding` warning for each proxy declaration.

Account proxies expose `id`, `name` and `status`.

#### Selecting phone numbers

Hosted and local runs can bind existing phone numbers.

```python
from mobilerun_functions import Context, PhoneNumber, PhoneNumbers

class Ctx(Context):
    line: PhoneNumber
    pool: list[PhoneNumber]
    lines: PhoneNumbers
```

In `--bindings-file`, use the number ID for `line` and an ordered list of IDs for `pool`.
The `lines` collection needs no entry and supports `list()` and `await get(id)`.

```json
{"line": "PHONE_NUMBER_ID", "pool": ["PHONE_NUMBER_ID", "ANOTHER_PHONE_NUMBER_ID"]}
```

Number handles expose `id`, `phone_number`, `state` and `messages`. Iterate
`ctx.line.messages.list(direction="inbound")` with `async for` and optionally pass `since`.
Each message has `id` and `info`.

#### Selecting accounts and mailboxes

Use a field name for each role. Every credential field requires a package. Several roles can
share one package. A single mailbox can declare a default label.

```python
from mobilerun_functions import Context, Credential, Credentials, Mailbox, Mailboxes, binding

class Ctx(Context):
    signup: Mailbox = binding(label="signup")
    inbox_pool: list[Mailbox]
    inboxes: Mailboxes
    sender: Credential = binding(package="com.example.app")
    accounts: list[Credential] = binding(package="com.example.app")
    store: Credentials = binding(package="com.example.app")
```

`inspect` reports each field in `requires.slots`, for example
`{"name":"accounts","kind":"credential","package":"com.example.app","many":true}`.
It also reports sorted unique packages in `requires.credentials` and sets `requires.mailbox`
for any mailbox field. Scripts without slots get an empty slot list.

Supply a YAML or JSON mapping with `--bindings-file`. For the example above, a cloud mapping
could look like this.

```yaml
signup: 00000000-0000-0000-0000-000000000001
inbox_pool: []
sender: 94805d07-f463-4a2d-b84d-bc4563049fe4
accounts: [94805d07-f463-4a2d-b84d-bc4563049fe4, 7a6b5c4d-3e2f-4a10-9b8c-7d6e5f4a3b2c]
```

A plain string always selects an **ID**. Lists take ordered IDs and can be empty.
The run key must have access to each resource. A credential ID must appear in the
metadata for the declared package. Use `ref(ctx.sender).id` to get its UUID.
Public tasks accept SDK `credentials=[{"id": ref(ctx.sender).id}]`.
Hosted run tasks do not accept that option yet.

For local runs, including `--cloud`, you can replace the two single-resource entries
above with exact selectors. Keep the list entries as they are.

```yaml
signup: {label: signup}
sender: {name: instagram-main}
```

The runner looks for exactly one case-sensitive match among accessible mailboxes or
within the credential's declared package. It reads metadata only, then opens the resource
by ID. Repeated selectors share a lookup within one run. Missing, ambiguous or inaccessible
resources fail before `main` with a `NotAvailableError` naming the slot.

Omit `signup` to use the declared default label. An explicit selection always overrides it.
Without a default, even a single available mailbox needs a selection. On hosted runs the
platform must supply IDs, including for fields with defaults. Hosted runs reject unresolved
selectors before connecting a device, even with `--cloud`. Local scripts run as trusted Python.

Collections load on demand and need no selection.
Iterate `ctx.inboxes.list()` with `async for` to receive mailbox handles; metadata such as
labels is in `box.info.label`. `await ctx.inboxes.get(box.id)` opens a mailbox by ID.
Iterate `ctx.store.list()` for credential handles with `login.info.credential_name`,
`login.info.fields` (SDK field rows, each with `.field_type`), and `login.package_name`.
`await ctx.store.get(ref(login).id)` opens a cloud or fake credential by owner UUID.
For both, `login.id` is the name and `login.info.id` is the UUID. Local files use
`await ctx.store.get(login.id)`, where `login.id` is `package/name`.
Tests can pass lists directly by slot name, such as `accounts=[login]`.

To use a private local file, replace the credential entries with these references.

```yaml
sender: {file: credentials.yaml, account: com.example.app/work}
accounts: {file: credentials.yaml, accounts: [com.example.app/work, com.example.app/shop]}
store: {file: credentials.yaml}
```

Relative `file` paths start in the directory containing the bindings file.
Keep values out of the bindings file. Unknown slots and inline credential objects are refused.
For a local script using only these three credential fields, run

```sh
python -m mobilerun_functions run function.py --input-file in.json --result-file out.json \
  --bindings-file bindings.yaml
```

Every cloud call in a local run uses `MOBILERUN_API_KEY` and `MOBILERUN_BASE_URL`
(default `https://api.mobilerun.ai/v1`): mailboxes, credentials, phone numbers, a `--device-target cloud` device,
the `Devices` binding, Tasks and AI. The runner captures these before importing the function.
Both `--cloud` and the
platform's `MOBILERUN_FUNCTIONS_ENV=cloud` select cloud adapters and accept only cloud references. Select a device separately with `--device-id`.

The local credentials file follows the cloud structure of package → credential name → fields.
Each slot sees only the package declared in its binding. Use `chmod 600` to keep the file private.

```yaml
com.example.app:
  work:
    username: example
    password: example-only
  shop:
    password: example-only
```

`Credential` exposes `package_name`, `info.credential_name` and `info.fields`
(SDK rows with `field_type`; metadata never exposes values). Cloud credentials are read in
three steps, all through mobilerun-core:

- The package listing, `GET /v1/credentials/packages/{packageName}` with `values=false`, shows
  which credentials the owner lists for the slot's package. A selected ID must appear in it; the package spelling is the owner's, so the runtime never compares package
  strings itself.
- The credential's metadata, `GET /v1/credentials/{id}` (no values), is read once the selection
  is made.
- Each `await type_credential(device, credential, field)` reads that one field with
  `GET /v1/credentials/{id}/fields/{field}?app=<foreground package>` and types it without
  returning or caching the value. The owner decides whether the credential applies to that app
  (including credentials for all apps). It refuses card and linked-vault sources on this route:
  they have no readable value, so typing them fails with `credential field not found` or `the
  credential does not apply to the foreground app`, never with details from the response.

The credential types only into the run's own bound device. The runtime observes the screen and
refuses to type unless the foreground app, as reported by `Observation.phone_state.package_name`,
equals the package the slot declares with `binding(package=...)` (plain equality on the
Android package name). An unknown foreground app, the system UI, or another package is refused
before any value is read. Core checks the foreground again before reading the field and, in the
same focus read that precedes the keystroke, once more as it types through its protected input
(`type_secret`), which also checks that an editable field is focused and types without
humanization. When the device or its backend cannot confirm a focused
field (for example a legacy tree), the call is refused; there is no fallback to plain typing.
The checks are successive reads, so the foreground can still change between them. These guards
stop a trusted script from typing into the wrong app or field when the device's screen is
hostile; they do not protect a secret from the script itself. While a field is read and typed,
core installs logging filters so that `MOBILERUN_LOG=debug` and handlers added mid-run do not
write the value; logger levels are not changed. Fetch and driver failures are reported with a
fixed message and without the value.

Coming from 0.2.x: see the breaking changes in [CHANGELOG.md](CHANGELOG.md).

`Mailbox.address` is the resolved address (or `None` when the owner has none).
Treat OTPs as secrets: type them when needed, never log or return them.
`await mailbox.wait_for_otp(sender=..., timeout=120, after=...)` returns the SDK OTP response
(read `.code` for the text) while
preserving leading zeros. Only a code received after the wait began (UTC), or after `after`
when you pass it, is returned. `mailbox.messages.list()` asynchronously iterates SDK message
metadata views with `.id` and `.info`. Only metadata listing is supported: the message
manager has no `get`, and listed messages expose no SDK I/O such as `refresh`.
No code yet (204) keeps polling; an unknown mailbox (404), a
conflict (409) or an auth error fails at once, and `timeout` raises `TimeoutError`. Adapter
I/O of a synchronous `main` (one without a device) runs on the runner's event loop, so
`asyncio.run(ctx.email.wait_for_otp()).code` is safe there.

Declaring `ai: AI` (no default, or `binding()` without options; at most one) gives an OpenAI-compatible client for the
platform AI: `ctx.ai.base_url` (the API base URL plus `/ai`, for example `https://api.mobilerun.ai/v1/ai`), `ctx.ai.api_key` (a bearer for that base URL
only) and `ctx.ai.openai()`, a new `openai.AsyncOpenAI` for it (needs `mobilerun-functions[ai]`,
else `NotAvailableError("ai", "install mobilerun-functions[ai]")`). `ai` is the one binding
that is cloud in both modes: it always calls the Mobilerun gateway, with your own key locally
(`MOBILERUN_API_KEY`, base URL defaulting as above) and with the platform's run credentials in
the cloud, where `api_key` is only a placeholder. Resolution makes no network call. Scoped
API keys are refused by the gateway, and usage is billed to the run's organization, not to
the function author. A missing key fails the run before `main`.

```python
async with ctx.ai.openai() as client:
    reply = await client.chat.completions.create(
        model="openai/gpt-4o", messages=[{"role": "user", "content": "Hello"}],
    )
```

The device is core's `Device`; its methods, arguments and results are documented in the
[mobilerun-core README and API docs](https://pypi.org/project/mobilerun-core/) (for example `observe`, `tap_element`, `swipe` with `ms`, `screenshot_bytes`,
`type`, `key`, `start_app`, `list_apps`, `push_file`, `pull_file`).

Declaring `tasks: Tasks` provides `await ctx.tasks.run(device_id=ctx.device.id, task=...,
output_schema=Model, max_steps=..., **options)`. It starts a task on the run's device and returns
a task object. Another device ID raises `NotAvailableError` before a request is made.
`await task.wait()` uses SDK semantics. Any task started by a binding is stopped when
the run ends, including on an error or cancellation, unless its wait already reported a terminal status. `await wait_or_stop(task, timeout=1800)` also stops the
task on deadline or cancellation and returns the SDK `TaskGetStatusResponse`, including failed
or cancelled statuses. Read `status`, `succeeded`, `message`, `output` and `steps`. The caller
validates structured `output`; Functions does not rewrite the owner's status on validation errors.
Public tasks accept typed SDK options such as `vision=True` and `execution_timeout=`.
The binding rejects `extra_body` because it can override the run device.
Hosted tasks accept `output_schema`, `max_steps` and `execution_timeout`; other options are refused.
`task.id` uses the public task ID once the owner reports it; until then a hosted task uses its
run-task ID. Public task collections support `get(id)` and asynchronous `list()`; these
collection reads are unavailable on hosted run tasks and fail explicitly before a request.

```python
from mobilerun_functions import wait_or_stop

class Login(BaseModel):
    logged_in: bool

task = await ctx.tasks.run(
    task="Check whether the user is logged in", device_id=ctx.device.id, output_schema=Login,
)
result = await wait_or_stop(task, timeout=1800)
if result.status == "completed" and result.output is not None:
    login = Login.model_validate(result.output)
```

In the platform the task goes through the run's own task routes, which hand the run's device
lease to the task and take it back when the task ends. Refusals surface as
`NotAvailableError("tasks", code)` with the code `device_lease_not_held`, `tasks_not_declared`,
`run_not_active` or `device_not_in_run`. With `--cloud` the public tasks API is used with your
own key. The `run` command without `--cloud` fails before `main` with
`NotAvailableError("tasks", "needs --cloud")`. To call the function directly, see
[Run agent steps with your own agent](#run-agent-steps-with-your-own-agent).
Tasks appears as `requires.tasks: true`; prefer deterministic device calls where possible.

Only `ctx.devices` creates and terminates resources, and it manages only devices. A created
device costs money and stays in your account until you terminate it. Tasks consume usage like
any task.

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
platform. Uploads record every call, even when an idempotency key is repeated. `ctx.files`
and `ctx.artifacts` are local sinks that record what the script does:
`ctx.files.uploads` holds each `RecordedUpload(file, data, path)` and `ctx.artifacts.added`
the `ArtifactRef`s. Their File ids are `local-1`, `local-2`, ... and never look like platform
ids; `ctx.artifacts.add` records any id you give it without checking it. `--files-dir DIR`
also writes each upload to `DIR/<id>-<name>` (the folder must exist). A `Context(RunInfo())`
you build in your own tests has the same sinks.

### Context members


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

### Control the device

Declare `device: Device` in your `Ctx` (see the bindings contract above). The device is core's
`Device`; it needs the `[device]` extra for local backends. A run without a device or without the platform's
environment raises `NotAvailableError` before `main`
is called; scripts never build a client or read the environment. The platform handles the
credentials and sets the API base URL in `MOBILERUN_BASE_URL`.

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
without it ADB. `ios` always uses the iOS Portal. `--device-target local` selects the local backend
for the run's `Device` binding.

Portal tokens and URLs are read by `mobilerun-core` from its own environment variables
(`MOBILERUN_ANDROID_PORTAL_TOKEN`, `MOBILERUN_IOS_PORTAL_TOKEN`, …); this package never reads or
passes them. The Android Portal needs a token; the iOS one may run without it. A missing serial,
URL or required token raises `NotAvailableError`.

### Run agent steps with your own agent

When your function declares `tasks: Tasks`, Mobilerun supplies hosted tasks on the platform and
you pass your own tasks for a local run.

Save this file as `check_login.py`. Set `package` to an app installed on your emulator.

```python
from pydantic import BaseModel

from mobilerun_functions import Context, Device, ScriptError, Tasks, script, wait_or_stop


class Input(BaseModel):
    package: str = "com.example.app"


class Check(BaseModel):
    signed_in: bool


class Ctx(Context):
    device: Device
    tasks: Tasks


@script
async def main(input: Input, ctx: Ctx) -> Check:
    await ctx.device.start_app(input.package)
    task = await ctx.tasks.run(
        task="Check whether the screen shows a signed-in account.",
        device_id=ctx.device.id,
        output_schema=Check,
        max_steps=5,
    )
    result = await wait_or_stop(task)
    if result.status != "completed" or result.output is None:
        raise ScriptError("login_check_failed", "The agent did not return a login check.")
    return Check.model_validate(result.output)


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
```

```sh
pip install "mobilerun-agents>0.1.0"
python check_login.py
```

- Push the same file to Mobilerun unchanged.
- The local run needs `mobilerun` and `mobilerun-agents`. `mobilerun-functions` itself needs neither.
- Use any object with the `Tasks` interface, or pass another agent to `LocalTasks`. A configured model may use LLM tokens.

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
Each local-only proxy declaration adds a `local_only_binding` warning.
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
| `--bindings-file` | YAML or JSON mapping from slot names to resource references. |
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
the input file shows its default). Echoed keys use serialization aliases; `inputSchema`
uses validation aliases, which may differ. It is there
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

Develop with `uv sync --frozen`,
`uvx --from mypy==1.11.2 mypy --python-executable .venv/bin/python`,
`uv run ruff check`, and `uv run pytest`.
