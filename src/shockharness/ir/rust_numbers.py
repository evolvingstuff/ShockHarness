"""The value of a Rust numeric literal: ``0xFFu8``, ``0o77``, ``0b1010``, ``1_000``,
``1.5e3``, ``2.0f32``, ``1f64``."""

import re

DIGIT_SEPARATOR = "_"
INTEGER_SUFFIX = re.compile(r"[ui](?:8|16|32|64|128|size)$")
FLOAT_SUFFIX = re.compile(r"f(?:32|64)$")
HEX_BASE = 16
OCTAL_BASE = 8
BINARY_BASE = 2
RADIX_PREFIXES = {"0x": HEX_BASE, "0o": OCTAL_BASE, "0b": BINARY_BASE}
PREFIX_LENGTH = 2


def parse_rust_number(raw: str) -> int | float:
    """The value of an ``integer_literal`` or ``float_literal`` token. In a radix literal
    ``f32`` would be digits, so only an integer suffix is removed there."""
    text = raw.replace(DIGIT_SEPARATOR, "").lower()
    prefix = text[:PREFIX_LENGTH]
    if prefix in RADIX_PREFIXES:
        digits = INTEGER_SUFFIX.sub("", text[PREFIX_LENGTH:])
        return int(digits, RADIX_PREFIXES[prefix])
    if FLOAT_SUFFIX.search(text) is not None:
        return float(FLOAT_SUFFIX.sub("", text))
    stripped = INTEGER_SUFFIX.sub("", text)
    if "." in stripped or "e" in stripped:
        return float(stripped)
    return int(stripped)
