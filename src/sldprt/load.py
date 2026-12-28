"""Decode a part or a Parasolid transmit into a B-rep model."""

from __future__ import annotations

from pathlib import Path

from .container import Container, open_container
from .parasolid import (
    BINARY_MAGIC,
    TEXT_PREAMBLE,
    Transmit,
    default_configuration,
    partitions,
    read_transmit,
)
from .properties import configuration_names
from .xt import text as xt_text
from .xt.binary import parse_nodes
from .xt.model import Model, build
from .xt.schema import Schema, SchemaError, resolve_schemas

DEFAULT_SCHEMA_ROOT = Path(__file__).resolve().parents[2] / "schemas"


class LoadError(Exception):
    pass


class ConfigurationError(LoadError):
    """The part does not hold the geometry of the configuration asked for."""


def configuration_id(container: Container, name: str | None = None,
                     found: dict[int, Transmit] | None = None) -> int | None:
    """The id of the configuration *name*, which must be saved with its
    geometry; without a name, of the one the part opens in."""
    if found is None:
        found = partitions(container)
    if name is None:
        return default_configuration(container, found)
    ident = next((i for i, n in configuration_names(container) if n == name), None)
    if ident is None:
        raise ConfigurationError(f'the part does not list the configuration "{name}"')
    if ident not in found:
        raise ConfigurationError(
            f'the part was saved without the geometry of the configuration "{name}"')
    return ident


def _schemas(transmit, root: Path) -> tuple[Schema, Schema | None]:
    try:
        return resolve_schemas(root, transmit.base_schema, transmit.schema_key)
    except SchemaError as missing:
        raise LoadError(
            f"the reader does not know this file's Parasolid version: {missing}") from missing


def load_model(path: str | Path, *, configuration: str | None = None,
               schema_root: Path | None = None) -> Model:
    """Decode a .SLDPRT, .x_t or .x_b into a model.

    A part has one geometry per configuration: *configuration* names the one
    to read, by default the one the part opens in
    (:class:`ConfigurationError` when its geometry was not saved).
    ``model.configuration`` is the name of the one read,
    ``model.configurations`` the names of all those the part lists (``None``
    and empty when it does not say)."""
    root = schema_root or DEFAULT_SCHEMA_ROOT
    data = Path(path).read_bytes()
    if data[:2] == BINARY_MAGIC or data.startswith(TEXT_PREAMBLE[:20]):
        transmit = read_transmit(data)
        base, current = _schemas(transmit, root)
        if transmit.form == "text":
            nodes = xt_text.parse_nodes(
                transmit.data[transmit.body_offset :].decode("latin-1"),
                base,
                current=current,
            )
        else:
            nodes, _ = parse_nodes(
                transmit.data, transmit.body_offset, base, current=current
            )
        return build(nodes)

    container = open_container(path)
    found = partitions(container)
    if not found:
        raise LoadError(f"{path}: no Parasolid partition found")
    ident = configuration_id(container, configuration, found)
    transmit = found[ident]
    base, current = _schemas(transmit, root)
    nodes, _ = parse_nodes(
        transmit.data, transmit.body_offset, base, current=current
    )
    model = build(nodes)
    model.from_partition = True
    names = configuration_names(container)
    model.configuration = dict(names).get(ident)
    model.configurations = tuple(name for _, name in names)
    return model
