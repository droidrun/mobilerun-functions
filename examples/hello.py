"""Turn a name into a greeting, with no context members or bindings.

python -m mobilerun_functions inspect examples/hello.py
python -m mobilerun_functions run examples/hello.py \
  --input-file in.json --result-file out.json

Bindings: none.
"""

from pydantic import BaseModel

from mobilerun_functions import script


class Input(BaseModel):
    name: str = "world"


class Output(BaseModel):
    message: str


@script
def main(input: Input) -> Output:
    return Output(message=f"Hello, {input.name}!")
