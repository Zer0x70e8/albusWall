# test_decorator: ``@configclass`` class-decoration semantics.
"""Three phases own the truth:
- declaration (the decorator runs): annotations -> fields -> Registry ``ConfigItem``;
- instance: reads and writes route to the Registry (all instances share one slot);
- class level: declared attributes are removed; use ``Cls.current()``.
"""

import pytest

from albuswall.configue import (
    MISSING,
    ConfigItem,
    DefaultNamespace,
    DeclarationError,
    ItemAlreadyRegisteredError,
    ItemHasNoValueError,
    ItemNotRegisteredError,
    RedeclarationError,
    configclass,
    get_file,
    get_item,
    get_value,
    new_namespace,
    register_file,
    register_item,
    set_value,
)
# The real helper, not the package's public alias: ``field`` takes ``Any`` for
# both arguments and validates them at ``FieldSpec`` construction, which is what
# the two "not callable" tests below exercise.
from albuswall.configue.models import field


# Full suite: only selected with ``-m full`` (see root conftest.py)
pytestmark = pytest.mark.full


@pytest.fixture(autouse=True)
def default_file(default_f):
    """All tests use the default namespace and file "f"."""
    return default_f


# ===========================================================================
# Field declaration: default / default_factory / required
# ===========================================================================

def test_plain_default_registered():
    @configclass(file="f", path="p")
    class Cfg:
        x: int = 1

    item = get_item(DefaultNamespace, "f", ("p", "x"))
    assert item.default == 1
    assert item.annotation is int
    assert item.file == "f"
    assert item.path == ("p", "x")


def test_default_factory_called_once_at_declaration():
    calls = []

    def factory():
        calls.append(1)
        return []

    @configclass(file="f", path="p")
    class Cfg:
        xs: list = field(default_factory=factory)

    assert len(calls) == 1                     # one evaluation, kept as a snapshot
    Cfg()                                      # no re-run on instantiation
    assert len(calls) == 1
    assert get_value(DefaultNamespace, "f", ("p", "xs")) == []


def test_no_redeclaration_path_reruns_a_factory():
    """All redeclaration paths share one snapshot: the factory runs once."""
    calls = []

    def factory():
        calls.append(1)
        return len(calls)

    @configclass(file="f", path="p")
    class Base:
        n: int = field(default_factory=factory)

    @configclass(file="f", path="p")
    class NoDefault:
        n: int                                  # no default -> share snapshot

    @configclass(file="f", path="p")
    class Again:
        n: int = field(default_factory=factory)  # same factory -> not re-run

    configclass(file="f", path="p")(Base)        # decorated again

    @configclass(file="f", path="p")
    class Sub(Base):                             # subclass, same slot
        pass

    assert len(calls) == 1
    assert get_item(DefaultNamespace, "f", ("p", "n")).default == 1
    for cls in (Base, NoDefault, Again, Sub):
        assert cls.current("n") == 1


def test_factory_added_by_a_later_declaration_raises():
    """Adding a factory after a required field is a late default: it raises."""
    calls = []

    @configclass(file="f", path="p")
    class A:
        xs: list

    with pytest.raises(ValueError, match="adds default_factory"):
        @configclass(file="f", path="p")
        class B:
            xs: list = field(default_factory=lambda: calls.append(1) or [])

    assert calls == []                             # the factory is not called
    assert get_item(DefaultNamespace, "f", ("p", "xs")).default is MISSING


def test_default_and_default_factory_are_exclusive():
    with pytest.raises(ValueError, match="cannot specify both"):
        field(default=1, default_factory=list)


def test_field_default_is_stored_as_declared():
    @configclass(file="f", path="p")
    class Cfg:
        x: int = field(default=7)

    assert get_item(DefaultNamespace, "f", ("p", "x")).default == 7
    assert Cfg().x == 7


def test_default_factory_name_is_not_a_declaration_value():
    """Choosing a factory by name is the resolver's job: pass a Callable."""
    with pytest.raises(TypeError, match="default_factory must be callable"):
        field(default_factory="session")


def test_default_factory_requires_a_callable():
    with pytest.raises(TypeError, match="default_factory must be callable"):
        field(default_factory=5)


def test_required_field_has_missing_default():
    @configclass(file="f", path="p")
    class Cfg:
        port: int

    assert get_item(DefaultNamespace, "f", ("p", "port")).default is MISSING
    assert get_value(DefaultNamespace, "f", ("p", "port")) is MISSING


def test_required_field_must_be_passed_on_init():
    @configclass(file="f", path="p")
    class Cfg:
        port: int

    with pytest.raises(TypeError, match="missing required argument: 'port'"):
        Cfg()

    assert Cfg(port=8080).port == 8080
    assert get_value(DefaultNamespace, "f", ("p", "port")) == 8080


def test_optional_field_may_be_omitted_on_init():
    @configclass(file="f", path="p")
    class Cfg:
        port: int = 8080

    assert Cfg().port == 8080                  # falls back to the Registry default
    assert Cfg(port=1).port == 1


# ===========================================================================
# Class-level access: current (dict.get) vs require (strict)
# ===========================================================================

def test_require_raises_when_a_declared_field_has_no_value():
    """Declared, no default, never written: current gives None, require raises."""
    @configclass(file="f", path="p")
    class Cfg:
        port: int

    assert Cfg.current("port") is None
    assert Cfg.current("port", 8080) == 8080
    with pytest.raises(ItemHasNoValueError) as ei:
        Cfg.require("port")
    assert ei.value.file == "f"
    assert ei.value.path == ("p", "port")

    Cfg.set_current("port", 8080)                    # both agree once set
    assert Cfg.require("port") == Cfg.current("port") == 8080


def test_instance_reads_use_require_not_current():
    """``obj.field`` reads strictly: a missing value raises, not None."""
    @configclass(file="f", path="p")
    class Cfg:
        port: int

    obj = Cfg(port=1)
    assert obj.port == 1

    set_value(DefaultNamespace, "f", ("p", "port"), MISSING)   # back to "no value"
    with pytest.raises(ItemHasNoValueError):
        obj.port                                                 # noqa: B018
    assert Cfg.current("port") is None                            # lenient read works


def test_instance_read_propagates_resolution_errors():
    """The guard only checks for a value; conversion errors still raise."""
    from albuswall.configue import ConversionError

    @configclass(file="f", path="p")
    class Cfg:
        port: int = 1

    set_value(DefaultNamespace, "f", ("p", "port"), "not-an-int")
    with pytest.raises(ConversionError):
        Cfg().port                                               # noqa: B018


def test_repr_follows_the_strict_read():
    """repr uses the same strict read: no value raises instead of reading None."""
    @configclass(file="f", path="p")
    class Cfg:
        port: int

    obj = Cfg(port=1)
    assert repr(obj) == f"{Cfg.__qualname__}(port=1)"

    set_value(DefaultNamespace, "f", ("p", "port"), MISSING)
    with pytest.raises(ItemHasNoValueError):
        repr(obj)


# ===========================================================================
# __init__ argument handling (mirrors dataclass)
# ===========================================================================

def test_init_positional_and_keyword():
    @configclass(file="f", path="p")
    class Cfg:
        host: str = "h"
        port: int = 1

    assert (Cfg().host, Cfg().port) == ("h", 1)

    Cfg("a")                                   # positional
    assert (Cfg.current("host"), Cfg.current("port")) == ("a", 1)

    Cfg("a", 2)
    assert (Cfg.current("host"), Cfg.current("port")) == ("a", 2)

    Cfg(port=3)                                # omitted fields leave the Registry
    assert (Cfg.current("host"), Cfg.current("port")) == ("a", 3)

    Cfg(host="b", port=4)
    assert (Cfg.current("host"), Cfg.current("port")) == ("b", 4)


def test_init_rejects_extra_positional():
    @configclass(file="f", path="p")
    class Cfg:
        x: int = 1

    with pytest.raises(TypeError, match="takes 1 positional"):
        Cfg(1, 2)


def test_init_rejects_unknown_keyword():
    @configclass(file="f", path="p")
    class Cfg:
        x: int = 1

    with pytest.raises(TypeError, match="unexpected keyword"):
        Cfg(nope=1)


def test_init_rejects_duplicate_value():
    @configclass(file="f", path="p")
    class Cfg:
        x: int = 1

    with pytest.raises(TypeError, match="multiple values"):
        Cfg(1, x=2)


def test_post_init_hook_is_called():
    @configclass(file="f", path="p")
    class Cfg:
        x: int = 1

        def __post_init__(self):
            self.x = 42

    assert Cfg().x == 42
    assert get_value(DefaultNamespace, "f", ("p", "x")) == 42


# ===========================================================================
# Registry routing (instance / class level / non-field attributes)
# ===========================================================================

def test_declared_fields_are_removed_from_class():
    @configclass(file="f", path="p")
    class Cfg:
        port: int = 8080

    with pytest.raises(AttributeError):
        Cfg.port                              # declared class attribute is gone

    assert Cfg.current("port") == 8080


def test_set_current_writes_registry():
    @configclass(file="f", path="p")
    class Cfg:
        port: int = 8080

    Cfg.set_current("port", 9)

    assert Cfg.current("port") == 9
    assert get_value(DefaultNamespace, "f", ("p", "port")) == 9
    assert Cfg().port == 9                    # a new instance sees it


def test_instance_write_goes_to_registry():
    @configclass(file="f", path="p")
    class Cfg:
        port: int = 8080

    a, b = Cfg(), Cfg()
    a.port = 1234

    assert b.port == 1234                     # shared slot
    assert get_value(DefaultNamespace, "f", ("p", "port")) == 1234


def test_non_field_attribute_stays_on_instance():
    @configclass(file="f", path="p")
    class Cfg:
        port: int = 8080

    a, b = Cfg(), Cfg()
    a.note = "hi"

    assert a.note == "hi"
    assert a.__dict__ == {"note": "hi"}
    assert not hasattr(b, "note")
    assert "note" not in DefaultNamespace.config_items


def test_registry_is_the_only_truth_source():
    @configclass(file="f", path="p")
    class Cfg:
        port: int = 8080

    set_value(DefaultNamespace, "f", ("p", "port"), 7777)

    assert Cfg().port == 7777
    assert Cfg.current("port") == 7777


# ===========================================================================
# Dunder methods: __repr__ / __eq__ / __hash__
# ===========================================================================

def test_repr_reads_current_values():
    @configclass(file="f", path="p")
    class Cfg:
        host: str = "h"

    cfg = Cfg()
    assert repr(cfg) == f"{Cfg.__qualname__}(host='h')"

    cfg.host = "other"                         # reads the current Registry value
    assert repr(cfg) == f"{Cfg.__qualname__}(host='other')"


def test_eq_is_within_class_only():
    @configclass(file="f", path="p1")
    class A:
        x: int = 1

    @configclass(file="f", path="p2")
    class B:
        x: int = 1

    assert A() == A()
    assert not (A() == B())                   # exact class only

    # One slot per path, so two instances of A are always equal
    A.set_current("x", 2)
    assert A() == A()


def test_unhashable_when_eq_and_not_frozen():
    @configclass(file="f", path="p")
    class Cfg:
        x: int = 1

    assert Cfg.__hash__ is None
    with pytest.raises(TypeError, match="unhashable"):
        hash(Cfg())


# ===========================================================================
# Injection: a dunder is added only when the class lacks it; hand-written wins
# ===========================================================================

def test_injected_getattribute_is_present_only_when_the_class_lacks_one():
    """Default path: inject a routing __getattribute__ when absent."""
    @configclass(file="f", path="p")
    class Cfg:
        port: int = 8080

    assert "__getattribute__" in Cfg.__dict__
    assert Cfg().port == 8080


def test_a_hand_written_dunder_is_never_overwritten():
    """One rule for all five injection points: hand-written dunders are kept.

    A hand-written ``__getattribute__`` takes over instance reads, so field
    routing is off; read fields via ``Cls.current`` / ``Cls.require`` instead.
    """

    def written_getattribute(self, name):
        if name == "port":
            return "hand-written read"
        return object.__getattribute__(self, name)

    @configclass(file="f", path="p")
    class Cfg:
        port: int = 8080

        __getattribute__ = written_getattribute

        def __init__(self):
            self.marker = "hand-written init"

        def __repr__(self):
            return "hand-written repr"

        def __eq__(self, other):
            return "hand-written eq"

        def __setattr__(self, name, value):
            object.__setattr__(self, name, value)

    assert Cfg.__dict__["__getattribute__"] is written_getattribute

    obj = Cfg()
    assert obj.marker == "hand-written init"          # __init__
    assert repr(obj) == "hand-written repr"           # __repr__
    assert (obj == Cfg()) == "hand-written eq"        # __eq__
    assert obj.port == "hand-written read"            # __getattribute__
    assert Cfg.current("port") == 8080                # registered; reads bypass it


# ===========================================================================
# Path normalization and repeated decoration
# ===========================================================================

def test_path_str_and_tuple_are_equivalent():
    @configclass(file="f", path="p")
    class A:
        x: int = 1

    @configclass(file="f", path=("p",))
    class B:
        x: int = 1

    assert get_item(DefaultNamespace, "f", ("p", "x")) is not None
    assert len([k for k in DefaultNamespace.config_items if k[1] == ("p", "x")]) == 1
    assert A.current("x") == B.current("x") == 1


def test_decorating_same_class_twice_is_idempotent():
    @configclass(file="f", path="p")
    class Cfg:
        x: int = 1

    again = configclass(file="f", path="p")(Cfg)

    assert again is Cfg
    assert again.current("x") == 1
    assert [k for k in DefaultNamespace.config_items if k[1] == ("p", "x")] == [
        (get_item(DefaultNamespace, "f", ("p", "x")).__class__ and next(
            k for k in DefaultNamespace.config_items if k[1] == ("p", "x")
        ))
    ]
    assert len([k for k in DefaultNamespace.config_items if k[1] == ("p", "x")]) == 1


def test_class_without_fields_registers_nothing():
    @configclass(file="f", path="p")
    class Empty:
        pass

    assert Empty.__fields__ == {}
    assert [k for k in DefaultNamespace.config_items if k[1][0] == "p"] == []
    assert repr(Empty()) == f"{Empty.__qualname__}()"


# ===========================================================================
# Default snapshot isolation
# ===========================================================================

def test_default_snapshot_is_isolated_from_source_object():
    """Mutable class-body values are deep-copied into the Registry."""
    source = [1, 2]

    @configclass(file="f", path="p")
    class Cfg:
        xs: list = source

    source.append(3)

    assert get_item(DefaultNamespace, "f", ("p", "xs")).default == [1, 2]


def test_mutable_default_is_shared_on_read():
    """Reads return the Registry's own object, so in-place edits are seen by all."""
    @configclass(file="f", path="p")
    class Cfg:
        xs: list = [1]

    Cfg().xs.append(2)

    assert get_value(DefaultNamespace, "f", ("p", "xs")) == [1, 2]
    assert Cfg.current("xs") == [1, 2]


# ===========================================================================
# Inheritance
# ===========================================================================

def test_subclass_redeclaration_without_default_keeps_base_default():
    @configclass(file="f", path="p")
    class Base:
        x: int = 1
        y: str = "s"

    @configclass(file="f", path="p")
    class Sub(Base):
        x: int                                # required here, base default kept

    assert get_item(DefaultNamespace, "f", ("p", "x")).default == 1
    assert set(Sub.__fields__) == {"x", "y"}
    assert Sub.current("x") == 1


def test_subclass_registers_inherited_fields_at_its_own_path():
    @configclass(file="f", path="base")
    class Base:
        x: int = 1

    @configclass(file="f", path="child")
    class Child(Base):
        y: int = 2

    assert Child.__fields__ == {"x": int, "y": int}
    assert get_item(DefaultNamespace, "f", ("child", "x")).default == 1
    assert get_item(DefaultNamespace, "f", ("child", "y")).default == 2
    assert get_item(DefaultNamespace, "f", ("child", "y")) is not get_item(
        DefaultNamespace, "f", ("base", "y")
    )
    # The two paths are different slots
    Child.set_current("x", 100)
    assert Base.current("x") == 1


def test_plain_subclass_inherits_decorator_behaviour():
    @configclass(file="f", path="p")
    class Base:
        x: int = 1

    class Child(Base):                        # undecorated: inherits injected dunders
        pass

    child = Child()
    assert child.x == 1
    child.x = 5
    assert Base.current("x") == 5


# ===========================================================================
# Declaration precedes registration: implicit rows, then upgraded
# ===========================================================================

def test_declaration_materializes_missing_file():

    @configclass(file="nofile", path="p")
    class Cfg:
        x: int = 1

    row = get_file(DefaultNamespace, "nofile")

    assert row is not None
    assert row.manual is False                     # implicit row: nobody registered it
    assert get_item(DefaultNamespace, "nofile", ("p", "x")) is not None
    assert Cfg().x == 1


def test_explicit_registration_promotes_declared_file():

    @configclass(file="nofile", path="p")
    class Cfg:
        x: int = 1

    row = register_file(DefaultNamespace, "nofile")

    assert row.manual is True
    assert get_item(DefaultNamespace, "nofile", ("p", "x")) is not None


# ===========================================================================
# Redeclaration: sharing / conflicts
# ===========================================================================


def test_declaration_without_default_shares_existing_item():
    @configclass(file="f", path="p")
    class A:
        x: int = 1

    @configclass(file="f", path="p")
    class B:
        x: int                                   # no default -> shares A's

    assert get_item(DefaultNamespace, "f", ("p", "x")).default == 1


def test_declaration_adding_default_raises():
    @configclass(file="f", path="p")
    class A:
        x: int

    with pytest.raises(ValueError, match="adds default"):
        @configclass(file="f", path="p")
        class B:
            x: int = 1


def test_conflicting_default_raises():
    @configclass(file="f", path="p")
    class A:
        x: int = 1

    with pytest.raises(ValueError, match="conflicting default"):
        @configclass(file="f", path="p")
        class B:
            x: int = 2

    with pytest.raises(RedeclarationError):          # reset_runtime does not bypass
        @configclass(file="f", path="p", reset_runtime=True)
        class C:
            x: int = 2


def test_conflicting_annotation_raises():
    @configclass(file="f", path="p")
    class A:
        x: int = 1

    with pytest.raises(ValueError, match="conflicting annotation"):
        @configclass(file="f", path="p")
        class B:
            x: str = "1"


def test_a_conflict_is_one_error_in_both_vocabularies():
    """One vocabulary for redeclaration: the declaration error is the table error."""
    @configclass(file="f", path="p")
    class A:
        x: int = 1

    with pytest.raises(RedeclarationError) as ei:
        @configclass(file="f", path="p")
        class B:
            x: int = 2

    exc = ei.value
    assert isinstance(exc, DeclarationError)         # declaration vocabulary
    assert isinstance(exc, ItemAlreadyRegisteredError)  # items-table vocabulary
    assert exc.file == "f" and exc.path == ("p", "x")
    assert "conflicting default" in exc.reason


def test_a_compatible_redeclaration_reuses_the_runtime_state():
    """A shape-compatible redeclaration only shares: written values survive."""
    @configclass(file="f", path="p")
    class A:
        x: int = 1

    A.set_current("x", 7)

    @configclass(file="f", path="p")
    class B:                                  # same annotation and default
        x: int = 1

    assert B.current("x") == 7
    assert B.require("x") == 7
    assert len([k for k in DefaultNamespace.config_items if k[1] == ("p", "x")]) == 1


def test_sharing_is_one_row_read_by_every_declaration():
    """Sharing points at the same item: a write through one class is read by the other."""
    @configclass(file="f", path="p")
    class A:
        x: int = 1

    @configclass(file="f", path="p")
    class B:
        x: int = 1

    rows = [k for k in DefaultNamespace.config_items if k[1] == ("p", "x")]
    assert len(rows) == 1

    A().x = 9                                  # write through A, read through B
    assert B().x == 9
    assert get_item(DefaultNamespace, "f", ("p", "x")).default == 1   # default frozen


def test_a_shared_default_makes_the_field_optional_here():
    """The shared row is the declaration of record: its default is adopted."""
    @configclass(file="f", path="p")
    class A:
        x: int = 42

    @configclass(file="f", path="p")
    class B:                                   # no default restated
        x: int

    assert B.__config_specs__["x"].has_default
    assert B().x == 42                         # no argument needed, no copy made
    assert B(x=7).x == 7
    assert get_item(DefaultNamespace, "f", ("p", "x")).default == 42


def test_a_slot_holding_a_default_factory_adopted_by_a_later_declaration():
    @configclass(file="f", path="p")
    class A:
        xs: list = field(default_factory=lambda: [1, 2])

    @configclass(file="f", path="p")
    class B:
        xs: list

    assert B().xs == [1, 2]


def test_a_slot_that_already_holds_a_value_needs_no_init_argument():
    """Required is a fact about the slot: an empty one is required, a filled one is not."""
    @configclass(file="f", path="p")
    class Cfg:
        x: int

    with pytest.raises(TypeError, match="missing required argument: 'x'"):
        Cfg()

    set_value(DefaultNamespace, "f", ("p", "x"), 5)          # a loader would do this
    assert Cfg().x == 5
    assert Cfg(x=6).x == 6


def test_a_string_annotation_matches_the_type_a_slot_was_registered_with():
    """A forward-ref string is compared by name, so a loader-registered row is shareable."""
    register_item(
        DefaultNamespace,
        ConfigItem(path=("p", "port"), file="f", annotation=int),
    )

    @configclass(file="f", path="p")
    class Cfg:
        port: "int"                            # what annotationlib hands back

    assert Cfg.__config_specs__["port"].has_default is False
    assert get_item(DefaultNamespace, "f", ("p", "port")).annotation is int
    set_value(DefaultNamespace, "f", ("p", "port"), "8080")
    assert Cfg().port == 8080                  # the row's own annotation converts


def test_a_string_annotation_for_another_type_still_conflicts():
    register_item(
        DefaultNamespace,
        ConfigItem(path=("p", "x"), file="f", annotation=int),
    )

    with pytest.raises(RedeclarationError, match="conflicting annotation"):
        @configclass(file="f", path="p")
        class Cfg:
            x: "str"


def test_reset_runtime_routes_the_redeclaration_through_the_table_force():
    """``reset_runtime=True``: redeclaration takes the items-table force path."""
    @configclass(file="f", path="p")
    class A:
        x: int = 1

    A.set_current("x", 7)
    assert A.current("x") == 7

    @configclass(file="f", path="p", reset_runtime=True)
    class B:
        x: int = 1

    assert B.current("x") == 1               # back to the declared default
    assert get_item(DefaultNamespace, "f", ("p", "x")).default == 1


# ===========================================================================
# Which node a field lands on
# ===========================================================================

def test_two_fields_do_not_collide():
    @configclass(file="f", path="p")
    class Cfg:
        host: str = "localhost"
        port: int = 8080

    assert get_item(DefaultNamespace, "f", ("p", "host")).default == "localhost"
    assert get_item(DefaultNamespace, "f", ("p", "port")).default == 8080


def test_nested_class_paths_are_distinct():
    @configclass(file="f", path="p")
    class A:
        x: int = 1

    @configclass(file="f", path=("p", "sub"))
    class B:
        x: int = 2

    assert get_item(DefaultNamespace, "f", ("p", "x")).default == 1
    assert get_item(DefaultNamespace, "f", ("p", "sub", "x")).default == 2


def test_an_empty_section_spelling_declares_the_file_top():
    """``path=""`` is "no section": the rows are the file's top-level keys.

    A section has no empty name, so ``("", "debug")`` and ``("debug",)`` are one
    row — the same node the reader gives back for a header-less ``debug = ...``.
    Declaring the empty spelling must therefore not leave a second row behind
    (and must not make a write-back spell a ``[]`` header).
    """
    @configclass(file="f.ini", path="")
    class Cfg:
        debug: bool = False

    item = get_item(DefaultNamespace, "f.ini", ("debug",))
    assert item is not None
    assert item.path == ("debug",)
    assert get_item(DefaultNamespace, "f.ini", ("", "debug")) is item   # one row
    assert Cfg.current("debug") is False

    set_value(DefaultNamespace, "f.ini", ("debug",), True)
    assert Cfg.require("debug") is True


def test_current_unknown_field_is_the_default_not_an_error():
    """``current`` has dict.get semantics: an unknown name returns the default."""

    @configclass(file="f", path="p")
    class Cfg:
        x: int = 1

    assert Cfg.current("y") is None                  # default is None
    assert Cfg.current("y", "fallback") == "fallback"
    assert Cfg.current("x") == 1                     # declared field unchanged
    assert Cfg.current("x", "fallback") == 1


def test_current_never_leaks_the_missing_sentinel():
    """A required field with no value also yields the default, never MISSING."""

    @configclass(file="f", path="p")
    class Cfg:
        x: int = field()

    assert Cfg.current("x") is None
    assert Cfg.current("x", 0) == 0


def test_require_unknown_field_raises_not_registered():
    @configclass(file="f", path="p")
    class Cfg:
        x: int = 1

    with pytest.raises(ItemNotRegisteredError, match="not registered"):
        Cfg.require("y")


def test_require_returns_the_value_of_a_declared_field():
    @configclass(file="f", path="p")
    class Cfg:
        x: int = 7

    assert Cfg.require("x") == 7

    set_value(DefaultNamespace, "f", ("p", "x"), 9)
    assert Cfg.require("x") == 9


# ===========================================================================
# Namespace argument
# ===========================================================================

def test_namespace_argument_isolates_declarations():

    other = new_namespace()
    register_file(other, "f")

    @configclass(file="f", path="p", namespace=other)
    class A:
        x: int = 1

    @configclass(file="f", path="p")             # default namespace, same path
    class B:
        x: int = 2

    assert get_item(other, "f", ("p", "x")).default == 1
    assert get_item(DefaultNamespace, "f", ("p", "x")).default == 2


def test_parameterized_annotations_do_not_share_by_their_bare_name():
    """``list[int]`` and ``list[str]`` both answer ``"list"``; they are not one type."""
    @configclass(file="f", path="p")
    class A:
        xs: list[int] = field(default_factory=list)

    with pytest.raises(RedeclarationError, match="conflicting annotation"):
        @configclass(file="f", path="p")
        class B:
            xs: list[str]
