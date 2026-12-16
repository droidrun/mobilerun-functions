"""Wait for a signup code without returning it. Creating a mailbox may cost money."""

from mobilerun.core.mailbox import CloudMailbox
from pydantic import BaseModel

from mobilerun_functions import Context, script


class Input(BaseModel):
    sender: str | None = None


class Output(BaseModel):
    address: str
    code_arrived: bool


@script(extensions=[CloudMailbox(label="signup")])
async def signup_mailbox(ctx: Context, inp: Input) -> Output:
    mailbox = ctx.extension(CloudMailbox)
    await mailbox  # Allocates a mailbox; may incur charges.
    try:
        await mailbox.wait_for_code(sender=inp.sender, timeout=60)
    except TimeoutError:
        return Output(address=mailbox.address, code_arrived=False)
    return Output(address=mailbox.address, code_arrived=True)
