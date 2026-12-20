"""Read slot selections once, without resolving their resources."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple

from mobilerun_core.domains import Credential, Mailbox, interface_of

from ..api.binding import valid_reference
from ..api.errors import NotAvailableError, RunnerFault
from ..script.entry import EntryPoint


class Selection(NamedTuple):
    """IDs or an exact selector for one slot, optionally backed by a local credentials file."""

    ids: list[str]
    file: Path | None = None
    selector: str | None = None


_SELECTOR_KEYS: dict[type, str] = {Mailbox: "label", Credential: "name"}


def _slot_ids(value: Any, many: bool) -> list[str] | None:
    entries = value if many else [value]
    if not isinstance(entries, list):
        return None
    if not all(valid_reference(entry) for entry in entries):
        return None
    return list(entries)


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
        if isinstance(value, dict):
            selector = _SELECTOR_KEYS.get(item.interface)
            named = not item.many and selector is not None and value.keys() == {selector}
            if named:
                if not valid_reference(value[selector]):
                    raise RunnerFault(invalid)
                result[name] = Selection([], selector=value[selector])
                continue
            local_source = not cloud and item.options.package and valid_reference(value.get("file"))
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
        ids = _slot_ids(value, item.many)
        if ids is None:
            raise RunnerFault(invalid)
        result[name] = Selection(ids, file)
    return result


def check_bound(
    entry: EntryPoint, ports: frozenset[str], bindings: dict[str, Selection], *, hosted: bool,
) -> None:
    for item in entry.bindings:
        skip = item.name in ports or not item.singular
        if skip:
            continue
        if item.options.label is not None:
            bindings.setdefault(item.name, Selection([], selector=item.options.label))
        if item.name in bindings:
            unresolved = hosted and bindings[item.name].selector is not None
            if unresolved:
                raise NotAvailableError(item.name, "hosted run requires an explicit ID")
            continue
        ref = f"{interface_of(item.interface).kind.upper()}_ID"
        if item.many:
            ref = f"[{ref}]"
        raise NotAvailableError(item.name, f"add '{item.name}: {ref}' to --bindings-file")
