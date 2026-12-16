"""Module-level declarations use the deployed function name."""

import pytest

from mobilerun_functions.errors import EntryError
from mobilerun_functions.function.entry import FunctionEntry


def test_module_functions_use_normalized_names(tmp_path):
    path = tmp_path / "functions.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\n"
        "def search_items(ctx: Context): return 1\n"
        "@script(name='custom-name')\n"
        "def other(ctx: Context): return 2\n"
    )
    assert [fn.deployed_name for fn in FunctionEntry.load_functions(path).scripts] == [
        "search-items",
        "custom-name",
    ]


def test_duplicate_deployed_names_are_rejected(tmp_path):
    path = tmp_path / "functions.py"
    path.write_text(
        "from mobilerun_functions import Context, script\n"
        "@script()\n"
        "def search_items(ctx: Context): pass\n"
        "@script(name='search-items')\n"
        "def another(ctx: Context): pass\n"
    )
    with pytest.raises(EntryError, match="Duplicate"):
        FunctionEntry.load_functions(path)
