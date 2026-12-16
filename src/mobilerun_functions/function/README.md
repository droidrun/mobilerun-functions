# Functions

Inspect, run and deploy plain Python functions.

Run results are limited to 512 KiB of compact UTF-8 JSON. Larger results fail
with `result_too_large` rather than producing a success envelope.

Each run provides `ctx.operator`, a new cloud agent operator containing the
declared cloud-native extensions. Inspection always declares a tasks requirement.
Constructing the operator does not authenticate; invoking it requires cloud
credentials and consumes credits.

## Naming

`@script(name="...")` sets the deployed name. Otherwise the Python name is
used with underscores replaced by hyphens. The schedule routine is `<name>-schedule`. Deploy warns when the name already
exists from another file.

## Webhook

Pass your own `WebhookEndpoint` as `webhook=` together with `schedule=`.
Deployment adds a final emit step: the function output is posted on success
only, never on failure. Server delivery depends on the backend's emit-webhook
setting. See [the demo](../../../examples/shopping_app.py).

| Path | Purpose |
| --- | --- |
| `entry.py` | Inspect function entry points |
| `decorator.py`, `script.py` | Declare and start deployed functions |
| `runner.py` | Validate input and run functions |
| `deployer.py` | Deploy and manage hosted functions |
| `models/` | Deployment and execution results |
