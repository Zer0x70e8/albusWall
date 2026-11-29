# exceptions: the only error roots.

"""``ConfigueError`` → ``DeclarationError`` / ``RegistryError`` / ``ReaderError``
/ ``ResolutionError`` / ``WriterError`` → concrete errors.

``RegistryError`` subclasses mix in ``LookupError`` / ``RuntimeError``, so coarse
callers keep working. ``WriterError`` mirrors ``ReaderError``: reading translates
a source into rows, writing translates changed rows back into a source.
"""


class ConfigueError(Exception):
    """Base of every configue error."""


# ── declaration time (@configclass execution) ─────────────────────────────
class DeclarationError(ConfigueError, ValueError):
    """Conflicting field declarations."""


# ── registry operations ──────────────────────────────────────────────────
class RegistryError(ConfigueError):
    """Base of table-operation errors."""


class ItemNotRegisteredError(RegistryError, LookupError):
    """Missing from table: no item for (file, path)."""
    def __init__(self, file: str, path):
        super().__init__(
            f"item not registered: file={file!r} path={path!r}"
        )
        self.file, self.path = file, path


class FileNotRegisteredError(RegistryError, LookupError):
    """Broken foreign key: the file of an item is not registered."""
    def __init__(self, path: str):
        super().__init__(f"file not registered: {path!r}")
        self.path = path


class FileAlreadyRegisteredError(RegistryError, RuntimeError):
    """Unique constraint on files.path."""
    def __init__(self, path: str):
        super().__init__(f"file already registered: {path!r}")
        self.path = path


class ItemAlreadyRegisteredError(RegistryError, RuntimeError):
    """Unique constraint on items.(file_id, path)."""
    def __init__(self, file: str, path):
        super().__init__(
            f"item already registered: file={file!r} path={path!r}"
        )
        self.file, self.path = file, path


class RedeclarationError(DeclarationError, ItemAlreadyRegisteredError):
    """One registration slot declared twice, with different content.

    The cross-layer error, so "declared twice" has one vocabulary: a caller
    catching the declaration layer's error or the table's sees the same failure.
    A *compatible* re-declaration is not an error; it reuses the row.

    :file: registered file key
    :path: item path
    :reason: which part disagreed (annotation, default, …)
    """
    def __init__(self, file: str, path, reason: str):
        self.file, self.path, self.reason = file, path, reason
        # ``Exception``, not ``super()``: the MRO sibling would take (file, path).
        Exception.__init__(
            self,
            f"item declared twice: file={file!r} path={path!r}: {reason}",
        )


class FileHasDependentItemsError(RegistryError, RuntimeError):
    """RESTRICT: a file still owns items, so it cannot be dropped."""
    def __init__(self, path: str, count: int):
        noun = "item" if count == 1 else "items"
        super().__init__(f"file has {count} dependent {noun}: {path!r}")
        self.path, self.count = path, count


class ItemHasDependentItemsError(RegistryError, RuntimeError):
    """RESTRICT: an item still has declared children, so it cannot be dropped.

    :file: registered file key
    :path: item path in the format's spelling
    :count: how many registered paths sit strictly under it
    """
    def __init__(self, file: str, path, count: int):
        noun = "item" if count == 1 else "items"
        super().__init__(
            f"item has {count} dependent {noun}: file={file!r} path={path!r}"
        )
        self.file, self.path, self.count = file, path, count


class ItemHasNoValueError(RegistryError, LookupError):
    """Guard hit: the item is registered but nothing ever gave it a value.

    Raised by :func:`albuswall.configue.registry.require_value`, so a declared
    field nobody set fails at the read instead of leaking ``MISSING`` or ``None``.
    """
    def __init__(self, file: str, path):
        super().__init__(f"item has no value: file={file!r} path={path!r}")
        self.file, self.path = file, path


# ── value resolution (interpolation + conversion/factory) ────────────────
class ResolutionError(ConfigueError):
    """Base of value-resolution errors."""


class InterpolationError(ResolutionError, ValueError):
    """Malformed placeholder syntax.

    :expression: the raw text being interpolated
    :reason: short cause (unclosed brace, empty name, ...)
    :position: 0-based offset into :expression:, when known
    """
    def __init__(
        self,
        expression: str,
        reason: str,
        position: int | None = None,
    ) -> None:
        self.expression = expression
        self.reason = reason
        self.position = position
        loc = f"at {position}: " if position is not None else ""
        super().__init__(f"interpolation {loc}{reason} | {expression!r}")


class ReferenceNotFoundError(ResolutionError, LookupError):
    """A placeholder name has no value in the given context."""
    def __init__(self, name: str):
        super().__init__(f"reference not found: {name!r}")
        self.name = name


class CircularReferenceError(ResolutionError, ValueError):
    """Placeholders expand into each other.

    :chain: ordered names forming the cycle, e.g. ``("a", "b", "a")``
    """
    def __init__(self, chain: tuple[str, ...]):
        super().__init__("circular reference: " + " -> ".join(chain))
        self.chain = chain


class ConversionError(ResolutionError, ValueError):
    """A value cannot be converted to the requested type.

    :value: the offending value
    :target: target type/name, e.g. ``"int"`` or a converter key
    :reason: short cause
    """
    def __init__(self, value: object, target: str, reason: str):
        super().__init__(f"cannot convert {value!r} to {target}: {reason}")
        self.value = value
        self.target = target
        self.reason = reason


class FactoryError(ResolutionError, RuntimeError):
    """A registered factory raised while building the value.

    Attach the original with ``raise FactoryError(...) from exc``.
    """
    def __init__(self, name: str, reason: str):
        super().__init__(f"factory {name!r} failed: {reason}")
        self.name = name
        self.reason = reason


# ── writing sources back ─────────────────────────────────────────────────
class WriterError(ConfigueError, RuntimeError):
    """Base of write-back errors."""


class FileWriteError(WriterError, OSError):
    """A config file could not be written back.

    :path: the file key the write went to
    :reason: the underlying failure as text
    """
    def __init__(self, path: str, reason: str):
        super().__init__(f"could not write back {path!r}: {reason}")
        self.path = path
        self.reason = reason


class FormatNotWritableError(WriterError, ValueError):
    """No writer is registered for a file's format.

    A format can be readable and unwritable on purpose: ``register_reader`` alone
    reads a plugin format, and writing stays refused until ``register_writer``
    gives that format name a writer.
    """
    def __init__(self, fmt: str, path: str):
        super().__init__(
            f"format {fmt!r} has no writer; cannot write back {path!r}"
        )
        self.fmt = fmt
        self.path = path


# ── reading sources ──────────────────────────────────────────────────────
class ReaderError(ConfigueError, ValueError):
    """Base of source-reading errors."""


class IniParseError(ReaderError):
    """Malformed INI line.

    :line_no: 1-based line number
    :line: offending line text
    :reason: short cause
    :src_name: source name, when the source is a real file
    """
    def __init__(
        self,
        line_no: int,
        line: str,
        reason: str,
        src_name: str | None = None,
    ) -> None:
        self.line_no = line_no
        self.line = line
        self.reason = reason
        self.src_name = src_name
        loc = f"{src_name}:" if src_name else ""
        super().__init__(f"{loc}line {line_no}: {reason} | {line!r}")

