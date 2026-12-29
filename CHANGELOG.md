# Changelog

## 0.3.1 (2026-12-29)

Hosted functions can bind existing phone numbers and read their messages through
`PhoneNumber`, `list[PhoneNumber]` and `PhoneNumbers`.
`Devices.create()` now waits up to 180 seconds for readiness by default.
`inspect` warns when a script declares a local-only proxy binding.

## 0.3.0 (2026-12-28): Core 3

Scripts can declare `Devices` to create, open, list and terminate account cloud devices.
Create failures during handle setup attempt to delete the device and report its ID.
Device create and terminate requests report sanitized cloud failures.
Device reads propagate SDK request errors. Missing credentials keep their Functions binding error.
The README shows how to run an agent step locally with your own agent and push the same script.

Requires `mobilerun-core>=3.0.0,<4` in the base dependency and every extra/group.
Cloud mailbox, credential and task resources follow the SDK contract. The runner keeps
credential package admission, foreground and run-device checks, quiet errors, and run-owned
hosted task routes.

Run-bound resources still accept the 0.2.0 calls `mailbox.wait_for_code()` (60 seconds),
`credentials.type_field(device, field, name=...)` and
`tasks.run(task, device=..., output=..., max_steps=..., timeout=...)`. The last call waits
and returns `ExecutionResult` with validated output. The Core contracts and their fakes
use the new methods below. Existing `from mobilerun_core import AsyncDevice` annotations
still work through Core's deprecated alias. Use `Device` from Functions in new scripts.
Local runs accept a single mailbox by `{label: signup}` and a credential by
`{name: instagram-main}` within its declared package. A mailbox can again declare
`binding(label="signup")`. Explicit selections override defaults. Hosted runs require IDs.
Use the run device for proxy status. A credential list now requires async iteration.
Protected input requires a focused field and an allowed app. If multiple credentials match,
`type_field` refuses before reading values. Select a credential by ID and use `type_credential`.
Open fake and cloud credentials with `await ctx.store.get(ref(login).id)` using the owner UUID.
Local file credentials use `package/name`.
For the 0.2.0 task call, hosted runs round the requested timeout up to whole seconds.
The runner no longer clamps it to 1–2700 seconds. The service validates the request.

| Previous surface | Core 3 surface |
|---|---|
| **Breaking** · Functions 0.2 refused APK installs and reinstalls, app uninstalls, stopping apps with data clearing, file deletion, proxy and location changes, locale and timezone changes, and Portal maintenance. | Scripts can run these actions when the device supports them and the run key has the required server permissions. |
| **Breaking** · `proxy: Proxy` and `await ctx.proxy.status()` | Declare `device: Device` and call `await ctx.device.proxy_status()`. The 0.2.0 `FakeProxy` was retired with device-bound `Proxy.status()`. Set `device.proxy_status.return_value` on an `AsyncMock(spec=Device)` to a Core `ProxyStatus` in tests. |
| **Breaking** · `run --credentials-file credentials.yaml` | `run --bindings-file bindings.yaml` with an entry per binding, for example `account: {file: credentials.yaml}`. The path is relative to the bindings file. Credentials files use package, account and fields. |
| `AccountProxy` (preview) | `Proxy` now exports Core’s account proxy. Its `status` property describes the account resource. |
| `AsyncDevice` | `Device` (the async core interface) |
| `CredentialInfo`, `MailboxInfo`, `MailboxMessage` exports | SDK object metadata at `.info`; message objects from `mailbox.messages.list()` |
| `await collection.list()` returning rows | `async for resource in collection.list()` returning bound handles |
| `credential.name`, `.package`, `.fields` | `.info.credential_name`, `.package_name`, `.info.fields[].field_type` |
| `resource.ref()` | `ref(resource)`; credential references use the owner's UUID, not the SDK name |
| `credential.type_field(device, field)` | `type_credential(device, credential, field)` |
| `mailbox.wait_for_code()` | `(await mailbox.wait_for_otp()).code` (SDK default timeout 120 seconds) |
| `mailbox.messages()` | `mailbox.messages.list()` (async iteration of metadata views with SDK rows at `.info`; no message I/O) |
| `tasks.run(task, device=..., output=...)` | `tasks.run(task=..., device_id=..., output_schema=...)` returns a task |
| `ExecutionResult` / `success` / `answer` | `await wait_or_stop(task)` returns SDK status (`status`, `succeeded`, `message`, `output`, `steps`) |
| automatic typed output validation | caller uses `Model.model_validate(status.output)` |
| task `resources=[credential]` | SDK `credentials=[{"id": ref(credential).id}]` on public tasks |
| hosted task `timeout=` | `execution_timeout=` for the owner limit; `wait_or_stop(..., timeout=)` for the wait deadline |

`Proxy`, `Proxies`, `PhoneNumber` and `PhoneNumbers` bindings are local-only.
Select individual resources by ID in `--bindings-file` or declare a collection for account-wide access.

Local file IDs stay `package/name`; local references are refused. Mailbox/credential misses
keep the existing `not found` binding reason. Device connections use `Devices.get`
or `LocalDevices.get` and close the handle before its SDK client.

Review fixes restore device reachability checks before `main`, public task IDs on hosted
tasks, and cleanup of unfinished started tasks at run exit (including errors and cancellation).
Task collection reads forward the inherited core collection contract; hosted collection reads
fail explicitly when unavailable. Listed credential UUIDs are canonicalized before selection.
