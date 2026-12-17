"""`ctx.files` and `ctx.artifacts` outside a hosted run, and the pieces shared with hosted runs."""

from __future__ import annotations

import array
import asyncio
import io
import json
import re
from pathlib import Path

import pytest
from script_source import script_source

from mobilerun_functions import (
    ArtifactFileExpiredError,
    ArtifactFileNotFoundError,
    ArtifactRef,
    Context,
    File,
    LocalArtifacts,
    LocalFiles,
    RunFilesLimitReachedError,
    RunInfo,
    RunNotActiveError,
    RunOutputError,
)
from mobilerun_functions._internal.runtime.run.payload import CHUNK_BYTES, Payload

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
README = (Path(__file__).parent.parent / "README.md").read_text()


def upload_and_add(body: str) -> str:
    return script_source(body, ret="None", is_async=True, before="\nimport json\n")


def test_local_run_records_uploads_and_artifacts_with_ids_that_are_not_platform_ids(run_script):
    result = run_script(upload_and_add(f"""
        file = await ctx.files.upload("kunden.xlsx", "{XLSX_MIME}", b"PK-xlsx")
        ref = await ctx.artifacts.add(file)
        dumped = [file.model_dump(mode="json", by_alias=True), ref.model_dump(by_alias=True)]
        print(json.dumps(dumped))
    """))
    assert result.code == 0, result.err
    file, ref = json.loads(result.out)
    assert file == {
        "id": "local-1", "filename": "kunden.xlsx", "mimeType": XLSX_MIME, "sizeBytes": 7,
        "purpose": None, "md5": None, "status": None, "source": None, "billed": None,
        "createdAt": None, "expiresAt": None, "url": None,
    }
    assert ref == {"fileId": "local-1", "kind": "output"}


def test_local_run_with_a_files_dir_writes_the_bytes_under_a_safe_name(run_script, tmp_path):
    target = tmp_path / "out"
    target.mkdir()
    result = run_script(upload_and_add("""
        await ctx.files.upload("../../escape.csv", "text/csv", b"a,b\\n")
        await ctx.files.upload("report.csv", "text/csv", b"c,d\\n")
    """), extra_args=["--files-dir", str(target)])
    assert result.code == 0, result.err
    assert sorted(path.name for path in target.iterdir()) == [
        "local-1-escape.csv", "local-2-report.csv",
    ]
    assert (target / "local-1-escape.csv").read_bytes() == b"a,b\n"
    assert not (tmp_path / "escape.csv").exists()


def test_files_dir_that_does_not_exist_fails_the_upload_not_the_runner(run_script, tmp_path):
    result = run_script(upload_and_add(
        'await ctx.files.upload("a.txt", "text/plain", b"x")'
    ), extra_args=["--files-dir", str(tmp_path / "missing")])
    assert result.code == 1
    assert result.envelope["error"]["code"] == "script_error"
    assert "FileNotFoundError" in result.envelope["error"]["message"]


def test_a_directly_built_context_records_for_the_authors_own_tests():
    ctx = Context(RunInfo())

    async def exercise():
        file = await ctx.files.upload("a.txt", "text/plain", io.BytesIO(b"abc"))
        by_file = await ctx.artifacts.add(file)
        by_id = await ctx.artifacts.add("11111111-1111-4111-8111-111111111111")
        again = await ctx.artifacts.add(file)
        return file, by_file, by_id, again

    file, by_file, by_id, again = asyncio.run(exercise())
    assert [(item.file.id, item.data) for item in ctx.files.uploads] == [("local-1", b"abc")]
    assert by_file == again == ArtifactRef(file_id=file.id, kind="output")
    assert by_id == ArtifactRef(file_id="11111111-1111-4111-8111-111111111111", kind="output")
    assert ctx.artifacts.added == [by_file, by_id]


def test_a_local_upload_leaves_the_callers_file_where_it_stood():
    handle = io.BytesIO(b"HEADabc")
    handle.seek(4)
    file = asyncio.run(Context(RunInfo()).files.upload("a.txt", "text/plain", handle))
    assert file.size_bytes == 3 and handle.tell() == 4


def test_local_sinks_are_the_default_members_of_every_context():
    ctx = Context(RunInfo())
    assert isinstance(ctx.files, LocalFiles)
    assert isinstance(ctx.artifacts, LocalArtifacts)


def test_adding_something_that_is_neither_a_file_nor_an_id_is_a_type_error():
    with pytest.raises(TypeError, match="File or a file id"):
        asyncio.run(Context(RunInfo()).artifacts.add(42))  # type: ignore[arg-type]


def test_file_reads_the_api_shape_and_dumps_it_back():
    file = File.model_validate({
        "id": "f1", "filename": "a.xlsx", "mimeType": XLSX_MIME, "sizeBytes": 3.0,
        "expiresAt": "2026-12-09T10:00:00Z", "status": "ready", "unknownFutureField": 1,
    })
    assert file.mime_type == XLSX_MIME and file.size_bytes == 3
    assert file.expires_at is not None and file.expires_at.day == 9
    assert file.model_dump(mode="json", by_alias=True)["mimeType"] == XLSX_MIME


# payload


def chunk_sizes(payload: Payload) -> list[int]:
    async def collect():
        return [len(chunk) async for chunk in payload.chunks()]

    return asyncio.run(collect())


def joined(payload: Payload) -> bytes:
    async def collect():
        return b"".join([chunk async for chunk in payload.chunks()])

    return asyncio.run(collect())


@pytest.mark.parametrize("make", [bytes, bytearray, memoryview])
def test_payload_takes_any_bytes_like_value(make):
    payload = Payload(make(b"abcdef"))
    assert payload.size == 6
    assert joined(payload) == b"abcdef"
    assert payload.read_all() == b"abcdef"


def test_payload_of_a_file_reads_from_where_it_stood_and_in_bounded_chunks():
    data = b"x" * (CHUNK_BYTES * 2 + 5)
    handle = io.BytesIO(b"HEAD" + data)
    handle.seek(4)
    payload = Payload(handle)
    assert payload.size == len(data)
    assert chunk_sizes(payload) == [CHUNK_BYTES, CHUNK_BYTES, 5]
    assert joined(payload) == data  # a second pass starts at the same place again
    assert payload.read_all() == data


def test_payload_counts_the_bytes_of_a_typed_memoryview_not_its_items():
    items = array.array("H", bytes([1, 2]) * (CHUNK_BYTES + 3))
    payload = Payload(memoryview(items))
    assert payload.size == len(items) * 2
    assert chunk_sizes(payload) == [CHUNK_BYTES, CHUNK_BYTES, 6]
    assert joined(payload) == items.tobytes()


def test_payload_of_a_bytes_value_is_chunked_too():
    assert chunk_sizes(Payload(b"y" * (CHUNK_BYTES + 1))) == [CHUNK_BYTES, 1]


def test_payload_refuses_a_text_file_and_a_stream_that_cannot_seek(tmp_path):
    text = tmp_path / "a.txt"
    text.write_text("abc")
    with text.open() as handle, pytest.raises(TypeError, match="mode 'rb'"):
        Payload(handle)  # type: ignore[arg-type]

    class Pipe(io.RawIOBase):
        def readable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return False

    with pytest.raises(TypeError, match="seekable"):
        Payload(io.BufferedReader(Pipe()))


def test_payload_fails_when_a_file_is_shorter_than_it_was_measured():
    handle = io.BytesIO(b"abcdef")
    payload = Payload(handle)
    handle.truncate(2)
    with pytest.raises(ValueError, match="ended before"):
        joined(payload)


# error mapping

CODES = {
    "run_not_active": RunNotActiveError,
    "artifact_file_not_found": ArtifactFileNotFoundError,
    "artifact_file_expired": ArtifactFileExpiredError,
    "run_files_limit_reached": RunFilesLimitReachedError,
}


@pytest.mark.parametrize(("code", "error_type"), CODES.items())
def test_api_codes_map_to_their_own_exception_type(code, error_type):
    error = RunOutputError.from_api(code, "refused", 409, 3)
    assert type(error) is error_type
    assert (error.code, error.message, error.status_code, error.retry_after_seconds) == (
        code, "refused", 409, 3,
    )
    assert str(error) == f"{code}: refused"


def test_every_documented_code_has_its_own_type_and_others_keep_their_code():
    documented = {
        "run_not_found", "run_not_active", "run_file_not_found", "run_file_invalid",
        "storage_limit_reached", "pending_uploads_limit", "upload_mismatch",
        "run_file_upload_unavailable", "idempotency_key_reused", "artifact_file_not_found",
        "artifact_file_not_ready", "artifact_file_expired", "artifact_file_not_eligible",
        "artifact_limit_reached", "run_files_limit_reached",
    }
    types = {RunOutputError.from_api(code, "m", 400, None).__class__ for code in documented}
    assert len(types) == len(documented) and RunOutputError not in types
    other = RunOutputError.from_api("brand_new_code", "m", 418, None)
    assert type(other) is RunOutputError and other.code == "brand_new_code"


# README


def test_the_readme_example_is_a_valid_script_that_needs_nothing_declared(tmp_path, capsys):
    from mobilerun_functions._internal.runtime import cli

    section = README.split("### Files and artifacts")[1].split("\n## ")[0].split("\n### ")[0]
    example = re.search(r"```python\n(.*?)```", section, re.S)
    assert example
    path = tmp_path / "files.py"
    path.write_text(example.group(1))
    assert cli.main(["inspect", str(path)]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["warnings"] == []
    assert document["requires"] == {
        "device": False, "credentials": [], "mailbox": False, "proxy": False, "tasks": False,
        "ai": False, "slots": [],
    }
