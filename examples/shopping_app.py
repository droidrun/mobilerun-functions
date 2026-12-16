"""Three functions in one file; agent tasks and scheduled runs consume credits."""

from mobilerun.models.webhooks import WebhookEndpoint
from pydantic import BaseModel

from mobilerun_functions import Context, Cron, Device, script


class SearchInput(BaseModel):
    product: str = "coffee"


class SummaryInput(BaseModel):
    product: str
    price: str


class SearchOutput(BaseModel):
    success: bool
    answer: str | None


class SummaryOutput(BaseModel):
    summary: str


# Register an endpoint with CloudWebhooks().register(...) and replace this ID.
endpoint = WebhookEndpoint(
    id="replace-with-your-endpoint-id",
    kind="http",
    url=None,
    state="ACTIVE",
    health="healthy",
    event_types=(),
)


@script(device=Device(country="DE"), name="shop-search")
async def search(ctx: Context, inp: SearchInput) -> SearchOutput:
    assert ctx.device is not None
    result = await ctx.operator.do(ctx.device, f"Find {inp.product} and report its price")
    return SearchOutput(success=result.success, answer=result.answer)


@script(
    device=Device(country="DE"),
    schedule=Cron("0 9 * * *", timezone="Europe/Berlin"),
    webhook=endpoint,
)
async def price_check(ctx: Context, inp: SearchInput) -> SearchOutput:
    assert ctx.device is not None
    result = await ctx.operator.do(ctx.device, f"Check the price of {inp.product}")
    return SearchOutput(success=result.success, answer=result.answer)


@script()
def summarize(ctx: Context, inp: SummaryInput) -> SummaryOutput:
    return SummaryOutput(summary=f"{inp.product}: {inp.price}")


# Default for the inspect command; deployment can select any named script.
__mobilerun_entry__ = "search"
