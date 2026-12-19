"""Read a selected mailbox address and wait for a fresh code without returning it.

Replace the sample mailbox ID with one you already own and set MOBILERUN_API_KEY.

python -m mobilerun_functions inspect examples/signup_mailbox.py
python -m mobilerun_functions run examples/signup_mailbox.py \
  --input-file in.json --result-file out.json \
  --bindings-file examples/bindings/signup_mailbox.yaml

Bindings: examples/bindings/signup_mailbox.yaml.
"""

from pydantic import BaseModel

from mobilerun_functions import Context, Mailbox, script


class Input(BaseModel):
    sender: str | None = None


class Output(BaseModel):
    address: str | None
    code_arrived: bool


class Ctx(Context):
    signup: Mailbox


@script
async def main(input: Input, ctx: Ctx) -> Output:
    try:
        await ctx.signup.wait_for_otp(
            **({"sender": input.sender} if input.sender is not None else {}), timeout=60,
        )
    except TimeoutError:
        return Output(address=ctx.signup.address, code_arrived=False)
    return Output(address=ctx.signup.address, code_arrived=True)
