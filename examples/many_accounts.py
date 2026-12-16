"""Use two separately named mailboxes. Creating mailboxes may cost money."""

from mobilerun.core.mailbox import CloudMailbox

from mobilerun_functions import Context, script


@script(
    extensions=[CloudMailbox(label="work", name="work"), CloudMailbox(label="shop", name="shop")]
)
async def many_accounts(ctx: Context) -> dict[str, str]:
    mailboxes = {ext.name: ext for ext in ctx.extensions if isinstance(ext, CloudMailbox)}
    for mailbox in mailboxes.values():
        await mailbox
    return {name: mailbox.address for name, mailbox in mailboxes.items()}
