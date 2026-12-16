"""A synchronous function without a device."""

from pydantic import BaseModel

from mobilerun_functions import Context, script


class Input(BaseModel):
    name: str = "world"


class Output(BaseModel):
    message: str


@script()
def hello(ctx: Context, inp: Input) -> Output:
    return Output(message=f"Hello, {inp.name}!")
