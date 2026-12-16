"""Create a mailbox and phone number and run an agent; costs money and LLM tokens."""

from mobilerun.core.credentials import CloudCredentials
from mobilerun.core.mailbox import CloudMailbox
from mobilerun.core.operator.cloud import CloudAgentOperator
from mobilerun.core.phone_number import CloudPhoneNumber
from pydantic import BaseModel

from mobilerun_functions import Context, Device, script


class Input(BaseModel):
    goal: str = "Open the sign-up screen"


class Output(BaseModel):
    success: bool
    mailbox: str
    number: str


@script(
    device=Device(),
    extensions=[CloudMailbox(label="work"), CloudPhoneNumber(country="US")],
)
async def multi_extension(ctx: Context, inp: Input) -> Output:
    assert ctx.device is not None
    mailbox = ctx.extension(CloudMailbox)
    number = ctx.extension(CloudPhoneNumber)
    vault = CloudCredentials()
    try:
        await mailbox  # Creates a mailbox; may require payment.
        await number  # Creates a number; may require payment.
        await vault.list()
        # Mailbox and number are not cloud-native agent tools.
        operator = CloudAgentOperator(extensions=[vault])
        result = await operator.do(ctx.device, inp.goal, max_steps=10)
        return Output(success=result.success, mailbox=mailbox.address, number=number.phone_number)
    finally:
        await vault.close()
