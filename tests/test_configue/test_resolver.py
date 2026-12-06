# test_resolver: interpolate ``${name}`` templates, then convert to a target type.

"""``interpolate`` is pure, expands template values recursively and rejects reference
cycles. ``convert`` resolves through namespace state (``ns.converters`` /
``ns.factories``); the module keeps no mutable state, and ``BUILTIN_CONVERTERS`` is the
read-only template each namespace copies. Error classes live in
``albuswall.configue.exceptions``.
"""

import datetime
import subprocess
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Literal, Optional, Union

import pytest

import albuswall.configue as configue
from albuswall.configue import (
    MISSING,
    CircularReferenceError,
    ConversionError,
    FactoryError,
    InterpolationError,
    ReferenceNotFoundError,
    ResolutionError,
    convert,
    interpolate,
    new_namespace,
    register_converter,
    register_factory,
)
from albuswall.configue.resolver import BUILTIN_CONVERTERS, convert_container


# full suite: selected only under ``-m full`` (see the root conftest.py)
pytestmark = pytest.mark.full


# ===========================================================================
# interpolate: basic substitution
# ===========================================================================

def test_plain_text_passes_through():
    assert interpolate("plain", {"a": "1"}) == "plain"


def test_single_placeholder_replaced():
    assert interpolate("${name}!", {"name": "bob"}) == "bob!"


def test_several_placeholders_in_one_template():
    out = interpolate("${host}:${port}/${path}", {
        "host": "localhost", "port": 5432, "path": "db",
    })
    assert out == "localhost:5432/db"


def test_missing_context_means_no_names():
    with pytest.raises(ReferenceNotFoundError):
        interpolate("${a}")


def test_non_str_values_become_text():
    assert interpolate("${n}", {"n": 5}) == "5"
    assert interpolate("${f}", {"f": 1.5}) == "1.5"
    assert interpolate("${b}", {"b": True}) == "true"
    assert interpolate("${n}", {"n": None}) == ""


def test_dollar_without_brace_is_literal():
    assert interpolate("a$b ${x}", {"x": "1"}) == "a$b 1"
    assert interpolate("$", {}) == "$"


def test_double_dollar_escapes_a_literal_placeholder():
    assert interpolate("$${a}", {"a": "1"}) == "${a}"
    assert interpolate("$${a} ${a}", {"a": "1"}) == "${a} 1"


def test_str_template_is_required():
    with pytest.raises(TypeError):
        interpolate(5)                                    # type: ignore[arg-type]


# ===========================================================================
# interpolate: how a name finds its value
# ===========================================================================

def test_exact_string_key_wins():
    context = {"db.host": "exact", "db": {"host": "nested"}}
    assert interpolate("${db.host}", context) == "exact"


def test_node_key_shaped_key_is_found():
    """``items_of`` maps are keyed by path tuples."""
    context: dict[Any, Any] = {("db", "host"): "h"}   # a path is not a ``str`` key
    assert interpolate("${db.host}", context) == "h"


def test_nested_mapping_is_walked():
    assert interpolate("${db.host}", {"db": {"host": "h"}}) == "h"


def test_nested_sequence_is_indexed():
    assert interpolate("${servers.1}", {"servers": ["a", "b"]}) == "b"


def test_custom_separator_is_used():
    assert interpolate("${db/host}", {"db": {"host": "h"}}, sep="/") == "h"


def test_colon_separator_walks_a_nested_mapping():
    assert interpolate("${db:host}", {"db": {"host": "h"}}) == "h"


def test_colon_separator_matches_the_node_key_shape():
    context: dict[Any, Any] = {("db", "host"): "h"}   # a path is not a ``str`` key
    assert interpolate("${db:host}", context) == "h"


def test_colon_separator_indexes_a_sequence():
    assert interpolate("${servers:1}", {"servers": ["a", "b"]}) == "b"


def test_dots_and_colons_may_be_mixed_in_one_name():
    context = {"a": {"b": {"c": "x"}}}
    assert interpolate("${a.b:c}", context) == "x"
    assert interpolate("${a:b.c}", context) == "x"


def test_an_exact_colon_key_still_wins():
    context = {"db:host": "exact", "db": {"host": "nested"}}
    assert interpolate("${db:host}", context) == "exact"


def test_a_single_sep_string_disables_the_others():
    with pytest.raises(ReferenceNotFoundError):
        interpolate("${db:host}", {"db": {"host": "h"}}, sep=".")


def test_sep_accepts_several_separators():
    assert interpolate("${db/host}", {"db": {"host": "h"}}, sep=("/",)) == "h"
    assert interpolate("${db:host}", {"db": {"host": "h"}}, sep=(".", ":")) == "h"


def test_empty_sep_is_rejected():
    with pytest.raises(ValueError):
        interpolate("${a}", {"a": "1"}, sep="")
    with pytest.raises(ValueError):
        interpolate("${a}", {"a": "1"}, sep=())


def test_name_is_trimmed():
    assert interpolate("${  a  }", {"a": "1"}) == "1"


def test_unresolvable_name_reports_the_whole_name():
    with pytest.raises(ReferenceNotFoundError) as exc:
        interpolate("${db.host}", {"db": {}})
    assert exc.value.name == "db.host"


def test_out_of_range_index_is_a_missing_reference():
    with pytest.raises(ReferenceNotFoundError):
        interpolate("${servers.9}", {"servers": ["a"]})


# ===========================================================================
# interpolate: recursive expansion and cycles
# ===========================================================================

def test_value_may_be_a_template_itself():
    context = {"url": "http://${host}:${port}", "host": "h", "port": 80}
    assert interpolate("${url}/api", context) == "http://h:80/api"


def test_repeated_placeholder_is_not_a_cycle():
    assert interpolate("${a}-${a}", {"a": "${b}", "b": "x"}) == "x-x"


def test_direct_cycle_is_detected():
    with pytest.raises(CircularReferenceError) as exc:
        interpolate("${a}", {"a": "${a}"})
    assert exc.value.chain == ("a", "a")


def test_mutual_cycle_is_detected():
    with pytest.raises(CircularReferenceError) as exc:
        interpolate("${a}", {"a": "${b}", "b": "${a}"})
    assert exc.value.chain == ("a", "b", "a")


def test_cycle_chain_starts_at_the_repeated_name():
    with pytest.raises(CircularReferenceError) as exc:
        interpolate("${x}", {"x": "${a}", "a": "${b}", "b": "${a}"})
    assert exc.value.chain == ("a", "b", "a")
    assert "a -> b -> a" in str(exc.value)


# ===========================================================================
# interpolate: syntax errors
# ===========================================================================

def test_unclosed_placeholder_reports_its_position():
    with pytest.raises(InterpolationError) as exc:
        interpolate("v=${a")
    assert exc.value.reason == "unclosed placeholder"
    assert exc.value.position == 2
    assert exc.value.expression == "v=${a"


def test_empty_name_is_rejected():
    with pytest.raises(InterpolationError) as exc:
        interpolate("${}")
    assert exc.value.reason == "empty placeholder name"


def test_nested_placeholder_in_name_is_rejected():
    with pytest.raises(InterpolationError) as exc:
        interpolate("${a${b}}")
    assert exc.value.reason == "nested placeholder in name"


def test_interpolation_errors_are_resolution_errors():
    cases = [
        InterpolationError("x", "reason"),
        CircularReferenceError(("a", "a")),
        ReferenceNotFoundError("a"),
    ]
    for error in cases:
        assert isinstance(error, ResolutionError)
    assert isinstance(InterpolationError("x", "reason"), ValueError)
    assert isinstance(CircularReferenceError(("a", "a")), ValueError)
    assert isinstance(ReferenceNotFoundError("a"), LookupError)


# ===========================================================================
# convert: pass-through and scalars
# ===========================================================================

@pytest.mark.parametrize("target", [None, object, Any, MISSING])
def test_no_target_returns_the_value_unchanged(ns, target):
    assert convert(ns, "5", target) == "5"


def test_already_exact_type_is_returned_as_is(ns):
    value = 5
    assert convert(ns, value, int) is value
    assert convert(ns, Path("/tmp"), Path) == Path("/tmp")


def test_str_target_keeps_text(ns):
    assert convert(ns, 5, str) == "5"


def test_int_and_float_targets(ns):
    assert convert(ns, "5", int) == 5
    assert convert(ns, "-5", int) == -5
    assert convert(ns, "1.5", float) == 1.5


def test_bool_target_accepts_config_spellings(ns):
    for text in ("1", "true", "TRUE", "yes", "on", "t"):
        assert convert(ns, text, bool) is True
    for text in ("0", "false", "no", "off", "", "f"):
        assert convert(ns, text, bool) is False


def test_bool_target_rejects_other_spellings(ns):
    with pytest.raises(ConversionError) as exc:
        convert(ns, "maybe", bool)
    assert exc.value.target == "bool"
    assert "not a boolean spelling" in exc.value.reason


def test_bool_value_passes_through_bool_target(ns):
    assert convert(ns, True, bool) is True


def test_int_target_coerces_bool_to_plain_int(ns):
    assert convert(ns, True, int) == 1
    assert type(convert(ns, True, int)) is int


def test_decimal_bytes_and_path_targets(ns):
    assert convert(ns, "1.10", Decimal) == Decimal("1.10")
    assert convert(ns, "ab", bytes) == b"ab"
    assert convert(ns, "a/b", Path) == Path("a/b")


def test_conversion_error_carries_value_and_target(ns):
    with pytest.raises(ConversionError) as exc:
        convert(ns, "abc", int)
    assert (exc.value.value, exc.value.target) == ("abc", "int")
    assert "int" in str(exc.value)


# ===========================================================================
# convert: typing constructs
# ===========================================================================

def test_optional_blank_means_none(ns):
    assert convert(ns, "", Optional[int]) is None
    assert convert(ns, "none", Optional[int]) is None
    assert convert(ns, "null", Optional[int]) is None
    assert convert(ns, "5", Optional[int]) == 5


@pytest.mark.parametrize("target", [
    Optional[bool], Optional[str], Optional[dict], bool | None, str | None,
])
def test_optional_blank_is_none_whatever_the_member_is(ns, target):
    """空值判定**先于**成员：``bool`` / ``str`` 会把空串当成一个值（``False`` / ``""``）。

    ``[source_trash] xdg_compat =``（空着写）的语义是"按平台默认"，而不是
    ``False``（那会关掉整条孤儿清理）；同样的道理，``log.level =`` 空着不是
    "级别叫空串"。这条是 ``convert`` 文档里"``Optional`` 的空值就是空文本 /
    ``none`` / ``null`` / ``~``"的实现。
    """
    for blank in ("", "   ", "none", "null", "~", "NONE", None):
        if blank is None:
            assert convert(ns, None, target) is None, (target, blank)
            continue
        assert convert(ns, blank, target) is None, (target, blank)


def test_a_union_without_none_keeps_the_blank_for_its_members(ns):
    """没有 ``None`` 成员的联合不受影响：空文本仍归第一个收得下它的成员。"""
    assert convert(ns, "", Union[str, int]) == ""


def test_union_uses_the_first_member_that_works(ns):
    assert convert(ns, "5", Union[int, str]) == 5
    assert convert(ns, "x", Union[int, str]) == "x"


def test_pep604_union_works(ns):
    assert convert(ns, "5", int | None) == 5
    assert convert(ns, "", int | None) is None


def test_union_failure_lists_every_member(ns):
    with pytest.raises(ConversionError) as exc:
        convert(ns, "x", int | float)
    assert "no member matched" in exc.value.reason


def test_literal_target_accepts_only_its_values(ns):
    assert convert(ns, "a", Literal["a", "b"]) == "a"
    assert convert(ns, "1", Literal[1, 2]) == 1
    with pytest.raises(ConversionError) as exc:
        convert(ns, "z", Literal["a", "b"])
    assert "not one of" in exc.value.reason


def test_list_target_splits_and_converts_items(ns):
    assert convert(ns, "1, 2,3", list[int]) == [1, 2, 3]
    assert convert(ns, "a,b", list[str]) == ["a", "b"]


def test_blank_text_is_an_empty_container(ns):
    assert convert(ns, "", list[int]) == []
    assert convert(ns, "   ", set[int]) == set()


def test_set_and_tuple_targets(ns):
    assert convert(ns, "b,a", set[str]) == {"a", "b"}
    assert convert(ns, "1,2", tuple[int, ...]) == (1, 2)
    assert convert(ns, "1,2", tuple[int, str]) == (1, "2")


def test_fixed_length_tuple_reports_arity_mismatch(ns):
    with pytest.raises(ConversionError) as exc:
        convert(ns, "1", tuple[int, str])
    assert "expected 2 items" in exc.value.reason


def test_dict_target_parses_json_and_converts_values(ns):
    assert convert(ns, '{"a": "1"}', dict[str, int]) == {"a": 1}
    assert convert(ns, "", dict[str, int]) == {}


def test_dict_target_rejects_broken_json(ns):
    with pytest.raises(ConversionError) as exc:
        convert(ns, "{oops", dict[str, int])
    assert "invalid JSON" in exc.value.reason


def test_non_str_input_is_accepted(ns):
    assert convert(ns, ("1", "2"), list[int]) == [1, 2]
    assert convert(ns, ["1", "2"], tuple[int, ...]) == (1, 2)


def test_custom_separator_is_used_for_sequences(ns):
    assert convert(ns, "1;2", list[int], separator=";") == [1, 2]


def test_bare_collection_targets(ns):
    assert convert(ns, "a,b", list) == ["a", "b"]
    assert convert(ns, "", "list") == []
    assert convert(ns, '{"a": 1}', "dict") == {"a": 1}


def test_unsupported_construct_is_reported(ns):
    with pytest.raises(ConversionError) as exc:
        convert(ns, "x", Callable[[int], int])
    assert "unsupported construct" in exc.value.reason


# ===========================================================================
# container values: only text leaves are interpreted, literals pass as-is
# (the single entry rule of convert_container)
# ===========================================================================

@pytest.mark.parametrize(
    ("value", "target", "expected"),
    [
        # text leaves follow the target; native leaves pass as-is, both ways
        ({"port": "5432"}, dict[str, int], {"port": 5432}),
        ({"port": 5432}, dict[str, int], {"port": 5432}),
        ({"n": 7}, dict[str, str], {"n": 7}),                 # not stringified
        ([1.5, "2"], list[int], [1.5, 2]),                    # not truncated
        ({"a": {"b": "1"}}, dict[str, dict[str, int]], {"a": {"b": 1}}),
        ([{"k": "1"}], list[dict[str, int]], [{"k": 1}]),
        ({"port": "5432"}, dict, {"port": "5432"}),           # bare: no guessing
        ({"port": "5432"}, object, {"port": "5432"}),         # object: nothing
        ({"port": "5432"}, str, {"port": "5432"}),            # scalar keeps shape
    ],
)
def test_convert_container_only_interpretes_text_leaves(ns, value, target, expected):
    assert convert_container(ns, value, target) == expected


def test_convert_container_passes_scalars_through(ns):
    """Non-containers are ``convert``'s job, not this one's."""
    assert convert_container(ns, "5432", int) == "5432"
    assert convert_container(ns, 5432, int) == 5432


# ===========================================================================
# type handler table: bare containers split / parse without typing items
# ===========================================================================

def test_bare_list_splits_without_converting_items(ns):
    assert convert(ns, "1,2", list) == ["1", "2"]
    assert convert(ns, [1, 2], list) == [1, 2]        # native items kept


def test_bare_dict_parses_without_converting_values(ns):
    assert convert(ns, '{"a": 1}', dict) == {"a": 1}
    assert convert(ns, {"a": 1}, dict) == {"a": 1}


def test_bare_tuple_and_set_split(ns):
    assert convert(ns, "1,2", tuple) == ("1", "2")
    assert convert(ns, "b,a", set) == {"a", "b"}


def test_namespace_converter_wins_over_the_handler_table(ns):
    register_converter(ns, list, lambda value: ["custom"])
    assert convert(ns, "a,b", list) == ["custom"]


def test_construct_handlers_cover_union_literal_and_containers(ns):
    assert convert(ns, "5", Union[int, bool]) == 5
    assert convert(ns, "b", Literal["a", "b"]) == "b"
    assert convert(ns, "1,2", tuple[int, ...]) == (1, 2)


# ===========================================================================
# convert: name targets and factories
# ===========================================================================

def test_named_builtin_targets(ns):
    assert convert(ns, "5", "int") == 5
    assert convert(ns, "yes", "bool") is True
    assert convert(ns, "", "none") is None


def test_named_factory_builds_the_value(ns):
    register_factory(ns, "upper", lambda value: str(value).upper())
    assert convert(ns, "abc", "upper") == "ABC"


def test_zero_argument_factory_is_called_with_nothing(ns):
    register_factory(ns, "token", lambda: "fixed")
    assert convert(ns, "ignored", "token") == "fixed"


def test_bare_callable_is_a_factory(ns):
    assert convert(ns, "4", lambda value: int(value) * 2) == 8


def test_factory_failure_becomes_factory_error(ns):
    register_factory(ns, "boom", lambda value: 1 / 0)
    with pytest.raises(FactoryError) as exc:
        convert(ns, "x", "boom")
    assert exc.value.name == "boom"
    assert "ZeroDivisionError" in exc.value.reason
    assert isinstance(exc.value.__cause__, ZeroDivisionError)


def test_factory_error_keeps_a_resolution_error_from_the_factory(ns):
    def factory(value):
        raise ConversionError(value, "inner", "deliberate")

    with pytest.raises(ConversionError):
        convert(ns, "x", factory)


def test_unknown_name_is_a_conversion_error(ns):
    with pytest.raises(ConversionError) as exc:
        convert(ns, "x", "definitely-not-registered")
    assert "no converter or factory registered" in exc.value.reason


def test_class_without_converter_uses_its_constructor(ns):
    assert convert(ns, "3", complex) == complex(3)
    assert convert(ns, "a", Path) == Path("a")


def test_class_constructor_failure_is_a_conversion_error(ns):
    class NeedsNumber:
        def __init__(self, value: int):
            self.value = int(value)

    with pytest.raises(ConversionError):
        convert(ns, "not-a-number", NeedsNumber)


def test_target_kinds_are_one_ordered_table(ns):
    """One ordered table dispatches name / type / callable targets: order wins."""

    class AsConstructor:
        def __init__(self, value):
            raise ValueError("constructor boom")

    class AsCallable:
        def __call__(self, value):
            raise ValueError("factory boom")

    with pytest.raises(ConversionError):
        convert(ns, "x", AsConstructor)           # type -> constructor
    with pytest.raises(FactoryError):
        convert(ns, "x", AsCallable())            # non-type callable -> factory


# ===========================================================================
# convert: deferred annotations (annotation *text* spelled as a type expression)
# ===========================================================================
#
# ``from __future__ import annotations`` hands every annotation over as text, so a
# compound declaration arrives as ``"int | None"`` instead of ``int | None``. The
# two spellings are one meaning, and these cases pin the equality: same input, same
# answer, whatever the module header says.

@pytest.mark.parametrize(("text", "target"), [
    ("str | None", Optional[str]),
    ("Optional[str]", Optional[str]),
    ("Optional[bool]", Optional[bool]),
    ("int | None", int | None),
    ("Dict[str, int]", dict[str, int]),
    ("Optional[Dict[str, str]]", Optional[dict[str, str]]),
    ("list[int]", list[int]),
    ("tuple[int, ...]", tuple[int, ...]),
    ("Literal['a', 'b']", Literal["a", "b"]),
])
def test_a_deferred_annotation_converts_like_its_object_spelling(ns, text, target):
    for value in ("", "5", "x", '{"a": "1"}', "true", "a"):
        try:
            expected = convert(ns, value, target)
        except ConversionError:
            with pytest.raises(ConversionError):
                convert(ns, value, text)
            continue
        got = convert(ns, value, text)
        assert got == expected, (text, value, got, expected)
        assert type(got) is type(expected)


def test_a_deferred_optional_blank_is_none(ns):
    """``"int | None"`` and ``int | None``: the blank text means "not set" either way."""
    assert convert(ns, "", "int | None") is None
    assert convert(ns, "8", "int | None") == 8
    assert convert(ns, "", "str | None") is None


def test_a_deferred_optional_bool_is_a_bool(ns):
    assert convert(ns, "true", "Optional[bool]") is True
    assert convert(ns, "0", "Optional[bool]") is False


def test_a_deferred_mapping_parses_json(ns):
    assert convert(ns, '{"small": 128}', "Dict[str, int]") == {"small": 128}
    assert convert(ns, '{"spec": "normal"}', "Optional[Dict[str, str]]") == {
        "spec": "normal",
    }


def test_a_deferred_annotation_is_served_only_when_every_name_is_known(ns):
    """The cross-check the write path relies on (``_serves_key``)."""
    from albuswall.configue.resolver._convert import _serves_key

    for text in ("str | None", "Optional[bool]", "Dict[str, int]", "list[int]"):
        assert _serves_key(ns, text) is True, text
    for text in ("Path", "Decimal", "Mapping[str, int]", "KeyBindings | None"):
        assert _serves_key(ns, text) is False, text


def test_a_deferred_annotation_may_name_a_registered_converter(ns):
    """A member the namespace serves by *name* still converts as that name."""
    register_converter(ns, "hexint", lambda value: int(str(value), 16))
    assert convert(ns, "ff", "hexint") == 255
    # …but an expression mixing it with a type stays unresolved: there is no
    # object form for "a name only this namespace can serve".
    with pytest.raises(ConversionError) as exc:
        convert(ns, "ff", "hexint | None")
    assert "no converter or factory registered" in exc.value.reason


def test_an_unresolvable_annotation_text_keeps_the_plain_error(ns):
    with pytest.raises(ConversionError) as exc:
        convert(ns, "x", "Mapping[str, int]")
    assert "no converter or factory registered" in exc.value.reason


def test_convert_container_reads_a_deferred_container_annotation(ns):
    """A container row's element types survive as text: ``"Dict[str, int]"``."""
    assert convert_container(ns, {"port": "5432"}, "Dict[str, int]") == {
        "port": 5432,
    }


# ===========================================================================
# conversion vocabulary is namespace state
# ===========================================================================

def test_custom_converter_by_type(ns):
    register_converter(ns, datetime.date, datetime.date.fromisoformat)
    assert convert(ns, "2024-05-01", datetime.date) == datetime.date(2024, 5, 1)


def test_custom_converter_is_reused_by_the_named_spelling(ns):
    register_converter(ns, int, lambda value: 42)
    assert convert(ns, "anything", int) == 42
    assert convert(ns, "anything", "int") == 42


def test_custom_converter_by_name(ns):
    register_converter(ns, "uuid", uuid.UUID)
    assert convert(ns, "12345678-1234-5678-1234-567812345678", "uuid") == uuid.UUID(
        "12345678-1234-5678-1234-567812345678"
    )


def test_registry_factory_wins_over_builtin_spelling(ns):
    register_factory(ns, "int", lambda value: "factory-wins")
    assert convert(ns, "5", "int") == "factory-wins"
    assert convert(ns, "5", int) == 5


def test_converter_failure_keeps_the_original_cause(ns):
    register_converter(ns, "strict", lambda value: int(value))
    with pytest.raises(ConversionError) as exc:
        convert(ns, "nope", "strict")
    assert isinstance(exc.value.__cause__, ValueError)


def test_converter_may_raise_its_own_conversion_error(ns):
    def strict(value):
        raise ConversionError(value, "strict", "deliberate")

    register_converter(ns, "strict", strict)
    with pytest.raises(ConversionError) as exc:
        convert(ns, "x", "strict")
    assert exc.value.reason == "deliberate"


def test_register_converter_requires_a_callable(ns):
    with pytest.raises(TypeError):
        register_converter(ns, int, 5)                     # type: ignore[arg-type]


def test_register_factory_validates_its_arguments(ns):
    with pytest.raises(TypeError):
        register_factory(ns, "", lambda: 1)
    with pytest.raises(TypeError):
        register_factory(ns, "ok", 5)                      # type: ignore[arg-type]


def test_registration_lands_on_the_namespace(ns):
    register_converter(ns, "shout", str.upper)
    register_factory(ns, "token", lambda: "t")
    assert ns.converters["shout"] is str.upper
    assert ns.factories["token"]() == "t"


def test_two_namespaces_do_not_share_converters():
    a, b = new_namespace(), new_namespace()
    register_converter(a, "shout", str.upper)
    assert convert(a, "hi", "shout") == "HI"
    with pytest.raises(ConversionError):                  # ``b`` never saw it
        convert(b, "hi", "shout")


def test_two_namespaces_do_not_share_factories():
    a, b = new_namespace(), new_namespace()
    register_factory(a, "token", lambda: "yes")
    assert convert(a, "", "token") == "yes"
    with pytest.raises(ConversionError):
        convert(b, "", "token")


def test_each_namespace_starts_from_the_builtin_template():
    a, b = new_namespace(), new_namespace()
    assert a.converters == BUILTIN_CONVERTERS
    assert a.converters is not BUILTIN_CONVERTERS        # a copy, not shared
    assert a.converters is not b.converters


def test_registration_does_not_mutate_the_builtin_template():
    register_converter(new_namespace(), "only-here", str.upper)
    assert "only-here" not in BUILTIN_CONVERTERS


def test_clear_restores_the_builtin_table():
    ns = new_namespace()
    register_converter(ns, "shout", str.upper)
    register_factory(ns, "token", lambda: "t")

    ns.clear()

    assert ns.converters == BUILTIN_CONVERTERS
    assert ns.factories == {}
    with pytest.raises(ConversionError):
        convert(ns, "hi", "shout")


def test_convert_requires_a_namespace():
    with pytest.raises(TypeError) as exc:
        convert("5", int)                                  # type: ignore[arg-type]
    assert "Namespace" in str(exc.value)


# ===========================================================================
# facade wiring: interpolation then conversion
# ===========================================================================

def test_interpolate_then_convert_pipeline(ns):
    context = {"db.host": "h", "db.port": "5432"}
    text = interpolate("${db.host}:${db.port}", context)
    assert convert(ns, text, str) == "h:5432"
    assert convert(ns, interpolate("${db.port}", context), int) == 5432


def test_public_names_resolve_through_the_facade():
    assert configue.interpolate is interpolate
    assert configue.convert is convert
    assert configue.register_converter is register_converter
    assert configue.register_factory is register_factory
    assert configue.resolver.interpolate is interpolate
    assert configue.resolver.BUILTIN_CONVERTERS is BUILTIN_CONVERTERS
    for name in (
        "ResolutionError",
        "InterpolationError",
        "ReferenceNotFoundError",
        "CircularReferenceError",
        "ConversionError",
        "FactoryError",
    ):
        assert getattr(configue, name) is getattr(configue.exceptions, name)


def test_resolver_import_does_not_pull_the_registry():
    """resolver imports only types / exceptions, so facade lazy loading holds."""
    repo_root = Path(configue.__file__).resolve().parents[2]
    code = (
        "import sys, albuswall.configue.resolver\n"
        "print(sorted(m for m in sys.modules if m.startswith('albuswall.configue.')))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        env={"PYTHONPATH": str(repo_root), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )
    modules = result.stdout.strip()
    assert "albuswall.configue.registry" not in modules
    assert "albuswall.configue.loader" not in modules
