"""The script contract shared by inspect and run."""

from __future__ import annotations

from typing import Any

from mobilerun_core.domains import Proxies

from ..._version import SDK_VERSION
from ..api.schema import dataset_key, model_schema
from .check import LOCAL_ONLY_BINDING, RETURN_ANNOTATION_MISSING, Issue
from .declarations import LOCAL_DOMAINS, requirements
from .entry import EntryPoint


def inspect_entry(entry: EntryPoint) -> dict[str, Any]:
    """Inspect the contract, raising SchemaError on unsupported schemas or dataset keys.

    Run calls this for the checks alone; inspect publishes the returned document.
    """
    warnings = []
    if entry.return_annotation_missing:
        warnings.append(
            Issue(
                RETURN_ANNOTATION_MISSING, "annotate the return type; no output is assumed"
            ).as_json()
        )
    for item in entry.bindings:
        if item.interface in LOCAL_DOMAINS:
            kind = "Proxies" if item.interface == Proxies else item.interface.__name__
            warnings.append(
                Issue(
                    LOCAL_ONLY_BINDING,
                    f"{item.name}: {kind} bindings work in local runs only; "
                    "hosted runs refuse them",
                ).as_json()
            )
    output = model_schema(entry.output_model, "serialization") if entry.output_model else None
    return {
        "ok": True,
        "entrypoint": entry.name,
        "async": entry.is_async,
        "inputSchema": model_schema(entry.input_model, "validation"),
        "outputSchema": output,
        "outputKind": entry.output_kind,
        "datasetKey": dataset_key(output)
        if entry.output_kind == "dataset" and output is not None
        else None,
        "sdkVersion": SDK_VERSION,
        "warnings": warnings,
        "requires": requirements(entry.bindings),
    }
