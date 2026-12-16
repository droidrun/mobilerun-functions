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
    accounts = await ctx.store.list()
    boxes = await ctx.inboxes.list()
    account = next((a for a in accounts if a.name.startswith(input.account_prefix)), None)
    box = next((b for b in boxes if b.label == input.mailbox_label), None)
    chosen = await ctx.store.get(account.name) if account else None
    if box:
        await ctx.inboxes.get(box.id)
    return Output(
        accounts={a.name: a.fields for a in accounts},
        mailbox_ids=[b.id for b in boxes],
        selected_account=chosen.name if chosen else None,
        selected_mailbox=box.id if box else None,
    )
