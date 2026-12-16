"""Read slot selections once, without resolving their resources."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple

from mobilerun_core.domains import Mailbox

from ..api.errors import NotAvailableError, RunnerFault
from ..script.entry import EntryPoint


class SlotRef(NamedTuple):
    """One selected resource: a plain string is a name (mailboxes: an id); `by_id` is an id."""

    value: str
    by_id: bool = False


class Selection(NamedTuple):
    refs: list[SlotRef]
    file: Path | None = None


ID_FORM_KEYS = frozenset({"id"})


def _reference(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _slot_ref(value: Any, credential_slot: bool) -> SlotRef | None:
    if _reference(value):
        return SlotRef(value)
    id_form = credential_slot and isinstance(value, dict) and value.keys() == ID_FORM_KEYS
    if id_form and _reference(value["id"]):
        return SlotRef(value["id"], by_id=True)
    return None


def _slot_refs(value: Any, many: bool, credential_slot: bool) -> list[SlotRef] | None:
    entries = value if many else [value]
    if not isinstance(entries, list):
        return None
    refs = [_slot_ref(entry, credential_slot) for entry in entries]
    return None if None in refs else [ref for ref in refs if ref is not None]


def read_bindings(entry: EntryPoint, path: str | None, cloud: bool) -> dict[str, Selection]:
    if path is None:
        return {}
    try:
        config = Path(path).expanduser().absolute()
        raw = config.read_text(encoding="utf-8")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            import yaml

            data = yaml.safe_load(raw)
    except ImportError:
        raise RunnerFault("YAML bindings need mobilerun-functions[device]") from None
    except OSError as exc:
        raise RunnerFault(f"cannot read bindings file: {exc}") from None
    except Exception:
        raise RunnerFault("cannot read bindings file") from None
    slots = {item.name: item for item in entry.bindings if item.slot}
    if not isinstance(data, dict):
        raise RunnerFault("bindings file must contain a slot mapping")
    if data.keys() - slots.keys():
        raise RunnerFault("bindings file contains an undeclared slot")
    result = {}
    for name, value in data.items():
        file = None
        item = slots[name]
        singular = item.singular
        key = "accounts" if item.many else "account"
        invalid = f"invalid binding for {name}; use references only"
        if isinstance(value, dict) and value.keys() != ID_FORM_KEYS:
            local_source = not cloud and item.options.package and _reference(value.get("file"))
            keys = {"file", key} if singular else {"file"}
            valid_source = local_source and value.keys() == keys
            if not valid_source:
                raise RunnerFault(invalid)
            try:
                file = config.parent / Path(value["file"]).expanduser()
            except RuntimeError:
                raise RunnerFault(invalid) from None
            if not singular:
                result[name] = Selection([], file)
                continue
            value = value[key]
        if not singular:
            raise RunnerFault(invalid)
        refs = _slot_refs(value, item.many, credential_slot=bool(item.options.package))
        if refs is None:
            raise RunnerFault(invalid)
        result[name] = Selection(refs, file)
    return result


def check_bound(entry: EntryPoint, ports: frozenset[str], bindings: dict[str, Selection]) -> None:
    for item in entry.bindings:
        skip = item.name in ports or not item.singular or item.name in bindings
        if skip:
            continue
        ref = "MAILBOX_ID" if item.interface is Mailbox else "ACCOUNT_NAME"
        if item.many:
            ref = f"[{ref}]"
        raise NotAvailableError(item.name, f"add '{item.name}: {ref}' to --bindings-file")
