"""Parse the XML a document holds, which whoever made the file wrote."""

from __future__ import annotations

from xml.etree.ElementTree import Element, ParseError

from .container import ContainerError, missing_module

__all__ = ["ParseError", "parse"]


def parse(text: str | bytes) -> Element:
    """The root of *text*. A document type or entity declaration, which
    SolidWorks never writes and which can expand without end, is refused."""
    try:
        from defusedxml import DefusedXmlException
        from defusedxml.ElementTree import fromstring
    except ImportError as exc:
        raise ContainerError(missing_module("defusedxml")) from exc
    try:
        return fromstring(text, forbid_dtd=True)
    except DefusedXmlException as exc:
        raise ContainerError(
            "refused: the file's XML declares a document type or entities, "
            "which SolidWorks does not write"
        ) from exc
