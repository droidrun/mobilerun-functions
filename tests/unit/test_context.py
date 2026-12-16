import pytest
from mobilerun.core.extensions import Extension

from mobilerun_functions import Context
from mobilerun_functions.function.files import HostedFiles


def test_extension_lookup(tmp_path):
    ext = Extension()
    ctx = Context(None, (ext,), (), HostedFiles(None, None, None))
    assert ctx.extension(Extension) is ext

    class Missing(Extension):
        pass

    with pytest.raises(LookupError, match="Missing"):
        ctx.extension(Missing)


def test_extension_lookup_rejects_ambiguous_matches():
    first = Extension()
    second = Extension()
    ctx = Context(None, (first, second), (), HostedFiles(None, None, None))

    with pytest.raises(LookupError, match="2 Extension extensions.*ctx.extensions"):
        ctx.extension(Extension)


def test_extension_lookup_subclass_matches_are_ambiguous_for_base():
    class Base(Extension):
        pass

    class First(Base):
        pass

    class Second(Base):
        pass

    first = First()
    second = Second()
    ctx = Context(None, (first, second), (), HostedFiles(None, None, None))

    with pytest.raises(LookupError, match="2 Base extensions.*ctx.extensions"):
        ctx.extension(Base)
    assert ctx.extension(First) is first
