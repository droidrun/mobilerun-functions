"""Read a selected phone number's state and count recent inbound messages.

Set MOBILERUN_API_KEY and replace the sample ID with a phone number you own.

python -m mobilerun_functions inspect examples/phone_number.py
python -m mobilerun_functions run examples/phone_number.py \
  --input-file in.json --result-file out.json \
  --bindings-file examples/bindings/phone_number.yaml

Bindings: examples/bindings/phone_number.yaml.
"""

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from mobilerun_functions import Context, PhoneNumber, script


class Input(BaseModel):
    minutes: int = 10


class Output(BaseModel):
    state: str | None
    inbound_count: int


class Ctx(Context):
    line: PhoneNumber


@script
async def main(input: Input, ctx: Ctx) -> Output:
    since = datetime.now(UTC) - timedelta(minutes=input.minutes)
    inbound_count = 0
    async for _ in ctx.line.messages.list(direction="inbound", since=since):
        inbound_count += 1
    return Output(state=ctx.line.state, inbound_count=inbound_count)
