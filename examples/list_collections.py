"""List collection metadata and pick the first account/mailbox matching input.

Copy the credentials sample to examples/credentials.yaml (mode 600) and set
MOBILERUN_API_KEY for the mailbox collection; no mailbox selection is needed.

python -m mobilerun_functions inspect examples/list_collections.py
python -m mobilerun_functions run examples/list_collections.py \
  --input-file in.json --result-file out.json \
  --bindings-file examples/bindings/list_collections.yaml

Bindings: examples/bindings/list_collections.yaml.
"""

from pydantic import BaseModel

from mobilerun_functions import Context, Credentials, Mailboxes, binding, script


class Input(BaseModel):
    account_prefix: str = "work"
    mailbox_label: str = "signup"


class Output(BaseModel):
    accounts: dict[str, list[str]]
    mailbox_ids: list[str]
    selected_account: str | None
    selected_mailbox: str | None


class Ctx(Context):
    store: Credentials = binding(package="com.example.app")
    inboxes: Mailboxes


@script
async def main(input: Input, ctx: Ctx) -> Output:
    accounts = [item async for item in ctx.store.list()]
    boxes = [item async for item in ctx.inboxes.list()]
    account = next(
        (a for a in accounts if a.info.credential_name.startswith(input.account_prefix)), None
    )
    box = next((b for b in boxes if b.info.label == input.mailbox_label), None)
    return Output(
        accounts={a.info.credential_name: [f.field_type for f in a.info.fields] for a in accounts},
        mailbox_ids=[b.id for b in boxes],
        selected_account=account.info.credential_name if account else None,
        selected_mailbox=box.id if box else None,
    )
