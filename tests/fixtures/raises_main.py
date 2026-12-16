from mobilerun_functions import Context, script


@script()
def main(ctx: Context) -> dict:
    raise ValueError("bad run")
