"""Classify text with the AI client; install the [ai] extra and set MOBILERUN_API_KEY.

python -m mobilerun_functions inspect examples/ai_classify.py
python -m mobilerun_functions run examples/ai_classify.py \
  --input-file in.json --result-file out.json

Bindings: none.
"""

from typing import Literal

from pydantic import BaseModel

from mobilerun_functions import AI, Context, script


class Input(BaseModel):
    text: str = "Where is my order?"


class Output(BaseModel):
    label: Literal["sales", "support", "other"]


class Ctx(Context):
    ai: AI


@script
async def main(input: Input, ctx: Ctx) -> Output:
    async with ctx.ai.openai() as client:
        reply = await client.chat.completions.create(
            model="openai/gpt-4o",
            messages=[
                {
                    "role": "system",
                    "content": "Reply with one label only: sales, support, or other.",
                },
                {"role": "user", "content": input.text},
            ],
        )
    label = (reply.choices[0].message.content or "").strip().rstrip(".").lower()
    return Output.model_validate(
        {"label": label if label in {"sales", "support", "other"} else "other"}
    )
