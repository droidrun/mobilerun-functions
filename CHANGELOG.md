# Changelog

## 0.3.0 — breaking

mobilerun-functions now runs on mobilerun-core's domain layer. It re-exports core's domains and
fakes unchanged; its own code is one generic binding that puts a resolved core resource on the
runner's event loop and applies the slot rule (a credential slot types only while its declared
package is in the foreground, only into the run's device, and opens only ids the owner lists for
that package). Every 0.2.x compatibility shape is removed.

Requires `mobilerun-core>=2.1.0,<3`, now a base dependency (it was an extra). The `[device]` and
`[local]` extras keep what they add on top.

### Removed or changed, and what to use instead

| 0.2.x | 0.3.0 |
|---|---|
| `await ctx.store.get(name)` (a credential by account name) | `await ctx.store.get(id)`; take the id from `await ctx.store.list()` (`info.id`). Cloud ids are UUIDs, local file ids are `package/name`. |
| `CredentialInfo(name, fields)` from `ctx.store.list()` | core's `CredentialInfo(id, package, name, fields)`; same name, new shape. `info.name` and `info.fields` still exist. |
| `Credentials` as Functions' own protocol | core's `Credentials` (`list()`, `get(id)`); the same object as `mobilerun_core.domains.Credentials`. |
| a plain string in a credential binding is an account **name** | a plain string is the credential **id**, for single and list slots. There is no lookup by name and no fallback. |
| `{id: "<id>"}` binding form | removed; write the id as a plain string. |
| local file binding `account: work`, `accounts: [work, shop]` | `account: com.example.app/work`, `accounts: [com.example.app/work, com.example.app/shop]` (`package/name`). |
| bound `Credential.fields` is a list | a tuple, as in core. Compare with `== ("password",)`. |
| `FakeCredential` / `FakeCredentials` with name lookup, never reading the screen | core's fakes (the same objects). `FakeCredentials.get(id)` (the id is `package/name` unless given), `list(package=...)` returns core's `CredentialInfo`; `FakeCredential.type_field` reads the screen once and types only while its package is in the foreground; `fields` is a tuple. |
| `FakeTasks.calls` with `task`, `device`, `output`, `max_steps`, `timeout` | core's `FakeTasks`: each call also records `resources` (as references) and `options`; the device must be a core `AsyncDevice` or a `FakeDevice`/mock that names its reference (`kind`, `ref()`). `records` is gone, `calls` holds the full record. |
| `ExecutionResult.device == "CloudDevice"` | the run's device id. `ExecutionResult` is core's `TaskResult` (same fields). |
| `ctx.tasks.run(..., resources=[...])` on hosted run tasks | refused before any request (`hosted run tasks do not take resources yet`); task options are refused too. The public task path (`--cloud`) takes `resources=[ctx.login]` and sends only the credential's id reference. |

New names (additions only; `__all__` removes nothing): `AsyncDevice`, `Devices`, `MailboxMessage`,
`NotCloudResolvable`, `Resource`, `ResourceRef` in `mobilerun_functions`;
`FakeDevice`, `FakeDevices`, `FakeMailboxes` in `mobilerun_functions.testing`.

Internals: `mobilerun_functions._internal` is private and now holds only `runtime/`; nothing outside
the two public modules should import it.

### Migrating a script

1. Bindings file: replace credential names with ids (`work` → the UUID from `list()`, local
   `work` → `com.example.app/work`); drop any `{id: ...}` wrapper.
2. Code that opened a credential by name: `accounts = await ctx.store.list()`, pick the row, then
   `await ctx.store.get(row.id)`.
3. Tests: build `FakeCredentials([FakeCredential(...)])` and open by id; give the fake device the
   package the credential declares as foreground; expect `fields` as a tuple.
