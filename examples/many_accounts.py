"""List the selected account names and mailbox addresses, without credential values.

Mailbox handles expose addresses, not IDs; the IDs are chosen in the bindings file.
Copy the credentials sample to examples/credentials.yaml (mode 600), replace
mailbox IDs with ones you already own, and set MOBILERUN_API_KEY.

python -m mobilerun_functions inspect examples/many_accounts.py
python -m mobilerun_functions run examples/many_accounts.py \
  --input-file in.json --result-file out.json \
  --bindings-file examples/bindings/many_accounts.yaml

Bindings: examples/bindings/many_accounts.yaml.
"""

from pydantic import BaseModel

from mobilerun_functions import Context, Credential, Mailbox, binding, script


class Input(BaseModel):
    pass


class Output(BaseModel):
    accounts: list[str]
    addresses: list[str | None]


class Ctx(Context):
    accounts: list[Credential] = binding(package="com.example.app")
    pool: list[Mailbox]


@script
async def main(input: Input, ctx: Ctx) -> Output:
    names = [account.info.credential_name for account in ctx.accounts]
    addresses = [mailbox.address for mailbox in ctx.pool]
    return Output(accounts=names, addresses=addresses)
