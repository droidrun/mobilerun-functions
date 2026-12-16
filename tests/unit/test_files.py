import httpx
import pytest

from mobilerun_functions.errors import FunctionsError
from mobilerun_functions.function.files import FileUploadError, HostedFiles


async def test_upload_without_run_id_rejects():
    with pytest.raises(FunctionsError, match="ctx.files works only in cloud runs"):
        await HostedFiles(None, None, None).upload("report.txt", b"hello")


async def test_hosted_upload_sequence(monkeypatch):
    import mobilerun_sdk

    calls = []

    class SDK:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            calls.append(("close",))

        async def post(self, path, **kwargs):
            calls.append(("post", path, kwargs))
            if path.endswith("/files"):
                return {
                    "data": {
                        "file": {"id": "file1"},
                        "upload": {
                            "url": "https://upload.invalid/secret",
                            "headers": {"x-upload": "x"},
                        },
                    }
                }
            return {"data": {}}

    class Http:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def put(self, url, **kwargs):
            calls.append(("put", url, kwargs))
            return httpx.Response(200, request=httpx.Request("PUT", url))

    monkeypatch.setattr(mobilerun_sdk, "AsyncMobilerun", SDK)
    monkeypatch.setattr(httpx, "AsyncClient", Http)
    file = await HostedFiles("run1", "key", "https://api.invalid").upload("x.txt", b"abc")
    assert file.id == "file1" and not hasattr(file, "path")
    assert [c[0] for c in calls] == ["post", "put", "post", "post", "close"]
    assert calls[0][1] == "/compute/runs/run1/files"
    assert calls[0][2]["body"] == {"filename": "x.txt", "mimeType": "text/plain", "sizeBytes": 3}
    assert calls[0][2]["options"]["headers"]["Idempotency-Key"]
    assert calls[1][2]["content"] == b"abc"
    assert calls[2][1] == "/compute/runs/run1/files/file1/confirm"
    assert calls[3][1] == "/compute/runs/run1/artifacts"
    assert calls[3][2]["body"] == {"fileId": "file1"}


async def test_upload_error_sanitized(monkeypatch):
    import mobilerun_sdk

    class SDK:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, *args, **kwargs):
            raise ValueError("SECRET_URL and KEY")

    monkeypatch.setattr(mobilerun_sdk, "AsyncMobilerun", SDK)
    with pytest.raises(FileUploadError) as error:
        await HostedFiles("run", "key", "url").upload("file", b"data")
    assert "SECRET" not in str(error.value)
    assert error.value.__cause__ is None


@pytest.mark.parametrize("name", ["../escape", "/absolute", "..", ""])
async def test_hosted_rejects_unsafe_names(name):
    with pytest.raises(FileUploadError):
        await HostedFiles("run", "key", "url").upload(name, b"data")


async def test_upload_rejects_oversized_bytes_and_path(tmp_path):
    data = b"x" * (50 * 1024 * 1024 + 1)
    path = tmp_path / "large"
    path.write_bytes(data)
    for value in (data, path):
        with pytest.raises(FileUploadError, match="size"):
            await HostedFiles("run", "key", "url").upload("x", value)


async def test_missing_credentials_before_read(tmp_path):
    with pytest.raises(FileUploadError, match="File upload failed"):
        await HostedFiles("run", None, None).upload("x", tmp_path / "missing")


async def test_signed_url_hidden_from_httpx_info_logs(monkeypatch, caplog):
    import logging

    import mobilerun_sdk

    class SDK:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, path, **kwargs):
            if path.endswith("/files"):
                return {
                    "data": {
                        "file": {"id": "f"},
                        "upload": {
                            "url": "https://upload.invalid/?token=SENTINEL_SECRET",
                            "headers": {},
                        },
                    }
                }
            return {}

    client = httpx.AsyncClient
    monkeypatch.setattr(mobilerun_sdk, "AsyncMobilerun", SDK)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(lambda req: httpx.Response(200)), **kw),
    )
    caplog.set_level(logging.INFO, logger="httpx")
    await HostedFiles("run", "key", "url").upload("x", b"x")
    assert "SENTINEL_SECRET" not in caplog.text


async def test_path_read_is_off_loop_and_bounded_after_stat(tmp_path, monkeypatch):
    import asyncio
    import threading
    from pathlib import Path
    from types import SimpleNamespace

    path = tmp_path / "file"
    path.write_bytes(b"x" * (50 * 1024 * 1024 + 1))
    original_stat = Path.stat
    original_open = Path.open
    main_thread = threading.get_ident()
    seen = []

    def stat(self, *args, **kwargs):
        if self == path:
            seen.append(("stat", threading.get_ident()))
            return SimpleNamespace(st_size=0)
        return original_stat(self, *args, **kwargs)

    class Reader:
        def __enter__(self):
            self.file = original_open(path, "rb")
            return self

        def __exit__(self, *args):
            self.file.close()

        def read(self, size):
            seen.append(("read", threading.get_ident(), size))
            return self.file.read(size)

    def open_file(self, *args, **kwargs):
        return Reader() if self == path else original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "open", open_file)
    with pytest.raises(FileUploadError, match="size"):
        await HostedFiles("run", "key", "url").upload("x", path)
    assert seen[0][0] == "stat" and seen[0][1] != main_thread
    assert seen[1][0] == "read" and seen[1][1] != main_thread
    assert seen[1][2] == 50 * 1024 * 1024 + 1
    assert asyncio.get_running_loop().is_running()
