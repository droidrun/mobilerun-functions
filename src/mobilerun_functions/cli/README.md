# CLI

Commands for users and the hosted worker.

Deploy selects module-level functions; see the [function guide](../function/README.md)
for naming, collision warnings and scheduled webhook delivery.

The worker gate approves element taps and app identifier installs without reinstall; it denies all other gated actions.

Hosted runs use `MOBILERUN_BASE_URL` for the device and files. Before importing
the function, the worker also sets `MOBILERUN_CLOUD_BASE_URL` to the same value,
overriding any conflicting framework setting. `MOBILERUN_API_KEY` supplies the cloud key.
Invalid input returns exit 2 before opening a device; execution failures return
exit 1 with a redacted result envelope.

| Path | Purpose |
| --- | --- |
| `function/` | Mobilerun plugin commands |
| `worker/` | Hosted worker protocol |
