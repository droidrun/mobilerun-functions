"""Errors raised by the functions add-on."""


class FunctionsError(Exception):
    """Base error for the functions add-on."""


class FileUploadError(FunctionsError):
    """A run file could not be uploaded or attached."""


class EntryError(FunctionsError):
    """The file has no usable top-level `main`."""


class InputError(FunctionsError):
    """The run input does not match `main`'s parameters."""


class DeployError(FunctionsError):
    """The server refused or did not finish a deployment."""


__all__ = [
    "DeployError",
    "FileUploadError",
    "EntryError",
    "ScriptRunError",
    "FunctionsError",
    "InputError",
]


class ScriptRunError(FunctionsError):
    """A script run returned a failure envelope."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class DeviceUnavailableError(FunctionsError):
    """No running device matches the declaration."""
