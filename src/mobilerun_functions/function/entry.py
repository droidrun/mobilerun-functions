"""Load and inspect a plain Python function entrypoint."""

import importlib.util
import inspect
import json
import sys
import typing
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from mobilerun.core.mailbox import CloudMailbox  # type: ignore[import-untyped]
from mobilerun.core.proxy import CloudFixedProxy, CloudRotatingProxy  # type: ignore[import-untyped]
from pydantic import BaseModel, TypeAdapter

from mobilerun_functions._version import __version__
from mobilerun_functions.config.settings import ENTRY_MARKER
from mobilerun_functions.errors import EntryError
from mobilerun_functions.function.context import Context
from mobilerun_functions.function.models.declaration import FunctionDeclaration
from mobilerun_functions.function.models.empty_input import EmptyInput
from mobilerun_functions.function.models.loaded_scripts import LoadedScripts
from mobilerun_functions.function.script import Script

# Hosted schema limits.
SCHEMA_MAX_DEPTH = 32
SCHEMA_MAX_NODES = 2000


# Keywords accepted by hosted schema validation.
SCHEMA_KEYWORDS = frozenset(
    (
        "type properties required items additionalProperties propertyNames anyOf oneOf allOf "
        "enum const default description format examples minimum maximum exclusiveMinimum "
        "exclusiveMaximum multipleOf minLength maxLength minItems maxItems uniqueItems "
        "minProperties maxProperties"
    ).split()
)
STANDARD_FORMATS = frozenset(("date-time", "date", "uuid", "uri", "email"))
PLATFORM_FORMATS = frozenset(("mobilerun-mailbox", "mobilerun-proxy"))
SCHEMA_CHILDREN = frozenset(("items", "additionalProperties", "propertyNames"))
SCHEMA_ARRAYS = frozenset(("anyOf", "oneOf", "allOf"))
COSMETIC_KEYWORDS = frozenset(
    ("title", "$defs", "$schema", "$id", "deprecated", "readOnly", "writeOnly")
)


@dataclass(frozen=True)
class FunctionEntry:
    fn: Callable[..., Any]
    is_async: bool
    declaration: FunctionDeclaration
    input_model: type[BaseModel]
    has_input: bool
    output: TypeAdapter[Any]

    @classmethod
    def from_file(cls, path: Path) -> "FunctionEntry":
        candidates = cls.load_functions(path)
        if candidates.marked:
            selected = [fn for fn in candidates.scripts if fn.name == candidates.marker]
            if len(selected) != 1:
                raise EntryError("entry marker does not identify one script")
        else:
            selected = candidates.scripts
        if len(selected) != 1:
            raise EntryError("set __mobilerun_entry__ or deploy with `mobilerun function deploy`")
        return cls.from_function(selected[0])

    @classmethod
    def load_functions(cls, path: Path, *, source: bytes | None = None) -> LoadedScripts:
        name = f"_mobilerun_function_{uuid.uuid4().hex}"
        directory = str(path.resolve().parent)
        try:
            spec = importlib.util.spec_from_file_location(name, path)
            if spec is None or spec.loader is None:
                raise ValueError(f"cannot load {path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            sys.path.insert(0, directory)
            try:
                code = compile(
                    source if source is not None else path.read_bytes(), str(path), "exec"
                )
                exec(code, module.__dict__)
                candidates = [value for value in vars(module).values() if isinstance(value, Script)]
                candidates = list({id(fn): fn for fn in candidates}.values())
                if len({fn.deployed_name for fn in candidates}) != len(candidates):
                    raise EntryError("Duplicate deployed script names")
                candidates.sort(key=lambda fn: fn.fn.__code__.co_firstlineno)
                return LoadedScripts(
                    candidates, getattr(module, ENTRY_MARKER, None), hasattr(module, ENTRY_MARKER)
                )
            finally:
                sys.path.remove(directory)
                sys.modules.pop(name, None)
        except EntryError:
            raise
        except (Exception, SystemExit) as exc:
            raise EntryError(f"failed to import {path.name}: {type(exc).__name__}") from exc

    @classmethod
    def from_function(cls, function: Script) -> "FunctionEntry":
        fn = function.fn
        try:
            signature = inspect.signature(fn)
            hints = typing.get_type_hints(fn)
            params = list(signature.parameters.values())
            if not 1 <= len(params) <= 2 or any(
                param.kind not in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD)
                for param in params
            ):
                raise EntryError(
                    "script must accept positional context and optional input model only"
                )
            if any(param.default is not inspect.Parameter.empty for param in params):
                raise EntryError(
                    "script parameters must not have defaults; use model field defaults"
                )
            if hints.get(params[0].name) is not Context:
                raise EntryError("script context parameter must be annotated Context")
            model: type[BaseModel] = EmptyInput
            if len(params) == 2:
                annotation = hints.get(params[1].name)
                if not isinstance(annotation, type) or not issubclass(annotation, BaseModel):
                    raise EntryError("script input must be annotated with a BaseModel subclass")
                cls._validate_aliases(annotation)
                if (
                    annotation is BaseModel
                    or annotation.__pydantic_root_model__
                    or not annotation.model_fields
                    or annotation.model_json_schema(mode="validation", by_alias=True).get("type")
                    != "object"
                ):
                    raise EntryError("input must be a pydantic model with fields (an object)")
                model = annotation
            return cls(
                fn,
                inspect.iscoroutinefunction(fn),
                function.declaration,
                model,
                len(params) == 2,
                TypeAdapter(hints.get("return", Any)),
            )
        except EntryError:
            raise
        except Exception as exc:
            raise EntryError(f"failed to inspect script: {type(exc).__name__}") from exc

    @staticmethod
    def _validate_aliases(model: type[BaseModel]) -> None:
        visited: set[type[BaseModel]] = set()

        def visit(annotation: object) -> None:
            if isinstance(annotation, type) and issubclass(annotation, BaseModel):
                if annotation in visited:
                    return
                visited.add(annotation)
                for name, field in annotation.model_fields.items():
                    validation = (
                        field.validation_alias if field.validation_alias is not None else name
                    )
                    serialization = (
                        field.serialization_alias if field.serialization_alias is not None else name
                    )
                    if not isinstance(validation, str) or validation != serialization:
                        raise EntryError(
                            f"field {name}: use Field(alias=...) only; different validation and "
                            "serialization aliases aren't supported"
                        )
                    visit(field.annotation)
            else:
                for argument in typing.get_args(annotation):
                    visit(argument)

        visit(model)

    def inspect(self) -> dict[str, Any]:
        try:
            input_schema = self._hosted_schema(
                self.input_model.model_json_schema(mode="validation", by_alias=True)
            )
            output_schema = self._hosted_schema(self.output.json_schema(mode="serialization"))
        except EntryError:
            raise
        except Exception as exc:
            raise EntryError(f"failed to generate schema: {type(exc).__name__}") from exc
        mailbox = next(
            (ext for ext in self.declaration.extensions if isinstance(ext, CloudMailbox)), None
        )
        requires: dict[str, Any] = {
            "device": self.declaration.device is not None,
            "credentials": [],
            "mailbox": mailbox is not None,
            "proxy": any(
                isinstance(ext, (CloudFixedProxy, CloudRotatingProxy))
                for ext in self.declaration.extensions
            ),
            "tasks": True,
            "ai": False,
        }
        if mailbox is not None and mailbox._label:
            if len(mailbox._label) > 255:
                raise EntryError("unsupported requires: mailboxLabel exceeds 255 characters")
            requires["mailboxLabel"] = mailbox._label
        result = {
            "ok": True,
            "entrypoint": self.fn.__name__,
            "async": self.is_async,
            "inputSchema": input_schema,
            "outputSchema": output_schema,
            "outputKind": "value",
            "datasetKey": None,
            "sdkVersion": __version__,
            "warnings": [],
            "requires": requires,
        }
        try:
            json.dumps(result, allow_nan=False)
        except (ValueError, TypeError) as exc:
            raise EntryError("unsupported schema: not strict JSON") from exc
        return result

    @staticmethod
    def _hosted_schema(schema: dict[str, Any]) -> dict[str, Any]:
        definitions = schema.get("$defs", {})

        def visit(node: Any, stack: tuple[str, ...] = ()) -> Any:
            if isinstance(node, bool):
                return node
            if not isinstance(node, dict):
                raise EntryError("unsupported schema: expected object or boolean")
            if "$ref" in node:
                ref = node["$ref"]
                if not ref.startswith("#/$defs/") or ref in stack:
                    raise EntryError("unsupported schema: recursive or external reference")
                resolved = visit(definitions[ref[len("#/$defs/") :]], (*stack, ref))
                return {**resolved, **visit({k: v for k, v in node.items() if k != "$ref"}, stack)}
            result = {}
            for key, value in node.items():
                if key in COSMETIC_KEYWORDS:
                    continue
                if key not in SCHEMA_KEYWORDS:
                    raise EntryError(f"unsupported schema: {key}")
                if key == "format" and value not in STANDARD_FORMATS | PLATFORM_FORMATS:
                    raise EntryError("unsupported schema: format")
                if key in SCHEMA_CHILDREN:
                    value = visit(value, stack)
                elif key == "properties":
                    value = {k: visit(v, stack) for k, v in value.items()}
                elif key in SCHEMA_ARRAYS:
                    value = [visit(v, stack) for v in value]
                result[key] = value
            if result.get("uniqueItems") is True:
                items = result.get("items")
                if not isinstance(items, dict) or items.get("type") not in {
                    "string",
                    "number",
                    "integer",
                    "boolean",
                    "null",
                }:
                    raise EntryError("unsupported schema: uniqueItems requires scalar items")
            return result

        converted = cast(dict[str, Any], visit(schema))
        nodes = 0

        def check_budget(value: Any, depth: int = 0) -> None:
            nonlocal nodes
            nodes += 1
            if nodes > SCHEMA_MAX_NODES:
                raise EntryError("unsupported schema: maximum nodes exceeded")
            if depth > SCHEMA_MAX_DEPTH:
                raise EntryError("unsupported schema: maximum depth exceeded")
            if isinstance(value, dict):
                for child in value.values():
                    check_budget(child, depth + 1)
            elif isinstance(value, list):
                for child in value:
                    check_budget(child, depth + 1)

        check_budget(converted)
        return converted
