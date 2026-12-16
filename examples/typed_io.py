"""Use Pydantic models for input validation and output schema generation."""

from pydantic import BaseModel

from mobilerun_functions import Context, script


class GreetingInput(BaseModel):
    name: str
    excited: bool = False


class GreetingOutput(BaseModel):
    message: str


@script()
def greet(ctx: Context, greeting: GreetingInput) -> GreetingOutput:
    punctuation = "!" if greeting.excited else "."
    return GreetingOutput(message=f"Hello, {greeting.name}{punctuation}")
