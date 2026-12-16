"""A declared function, callable locally or on the hosted service."""

import re
from collections.abc import Callable
from typing import Any

from mobilerun_sdk.types.compute.functions.version_retrieve_response import Data as Version
from mobilerun_sdk.types.compute.serverless_function import LatestVersion
from pydantic import BaseModel, ValidationError

from mobilerun_functions.errors import FunctionsError, InputError, ScriptRunError
from mobilerun_functions.function.cloud_runner import FunctionCloudRunner
from mobilerun_functions.function.models.declaration import FunctionDeclaration


class Script:
    def __init__(
        self, fn: Callable[..., Any], declaration: FunctionDeclaration, name: str | None = None
    ) -> None:
        self.name = fn.__name__
        self.deployed_name = (name if name is not None else self.name).replace("_", "-")
        if not re.fullmatch(r"[A-Za-z0-9-]+", self.deployed_name):
            raise ValueError("Script name must contain only letters, digits and hyphens")
        self.fn = fn
        self.declaration = declaration

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.fn(*args, **kwargs)

    async def start(self, inp: BaseModel | None = None, /, **fields: Any) -> Any:
        """Run the deployed version; a declared device may incur phone charges."""
        from mobilerun_functions.function.entry import FunctionEntry

        if inp is not None and fields:
            raise ValueError("Pass either an input model or keyword fields, not both")
        entry = FunctionEntry.from_function(self)
        if inp is not None and not isinstance(inp, entry.input_model):
            raise InputError("Input must be an instance of the script's input model")
        try:
            validated = entry.input_model.model_validate(inp if inp is not None else fields)
            inputs = validated.model_dump(mode="json", by_alias=True)
        except ValidationError:
            raise InputError("Input validation failed") from None
        runner = FunctionCloudRunner()
        try:
            function = await runner.find_function(self.deployed_name)
            if function is None or function.latest_ready_version is None:
                raise FunctionsError(
                    f"{self.deployed_name} isn't deployed or has no ready version; "
                    "run `mobilerun function deploy <file>`"
                )
            version = function.latest_ready_version
            metadata: LatestVersion | Version
            if function.latest_version is None or function.latest_version.version != version:
                metadata = await runner.version(function.id, version)
            else:
                metadata = function.latest_version
            device_id = None
            requires_device = metadata.requires.device if metadata.requires is not None else False
            if requires_device:
                from mobilerun_functions.function.device_resolver import DeviceResolver

                spec = await runner.device_spec(function.id, version)
                if spec is None:
                    raise FunctionsError(
                        "Deployed script has no device specification; redeploy the script."
                    )
                async with DeviceResolver() as resolver:
                    device_id = await resolver.resolve(spec)
            result = await runner.run(function.id, inputs, device_id, version)
            if result.status != "done" or result.outcome != "succeeded":
                code = result.error_code or result.outcome or result.status
                raise ScriptRunError(code, f"Hosted run failed: {code}")
            return result.result
        finally:
            await runner.aclose()
