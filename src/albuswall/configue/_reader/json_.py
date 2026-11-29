# _reader.json_: JSON source -> one Raw at the root.

from __future__ import annotations

import json
from typing import Iterator

from ..types import ROOT, NodeKey, Source
from .events import Origin, Raw
from .source import read_text, source_name


def read_json_events(source: Source, *, root: NodeKey = ROOT) -> Iterator[Raw]:
    """Whole JSON tree as a single event; the loader does the flattening."""
    data = json.loads(read_text(source))
    yield Raw(root, data, Origin(source_name(source)))
