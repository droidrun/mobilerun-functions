"""Read slot selections once, without resolving their resources."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple

from mobilerun_core.domains import Mailbox

from ..api.errors import NotAvailableError, RunnerFault
from ..script.entry import EntryPoint


class Selection(NamedTuple):
    """The ids selected for one slot; `file` is a local credentials file."""

    ids: list[str]
    file: Path | None = None


def _reference(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _slot_ids(value: Any, many: bool) -> list[str] | None:
    entries = value if many else [value]
    if not isinstance(entries, list):
        return None
    if not all(_reference(entry) for entry in entries):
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
        ids = _slot_ids(value, item.many)
        if ids is None:
            raise RunnerFault(invalid)
        result[name] = Selection(ids, file)
    return result


def check_bound(entry: EntryPoint, ports: frozenset[str], bindings: dict[str, Selection]) -> None:
    for item in entry.bindings:
        skip = item.name in ports or not item.singular or item.name in bindings
        if skip:
            continue
        ref = "MAILBOX_ID" if item.interface is Mailbox else "CREDENTIAL_ID"
        if item.many:
            ref = f"[{ref}]"
        raise NotAvailableError(item.name, f"add '{item.name}: {ref}' to --bindings-file")
