"""Encode and decode the bencode format used by BitTorrent metainfo files."""

from dataclasses import dataclass

DEFAULT_MAX_SIZE = 64 * 1024 * 1024
DEFAULT_MAX_DEPTH = 64
DEFAULT_MAX_ITEMS = 1_000_000
_MAX_INTEGER_DIGITS = 4096

type Key = bytes | str
type Value = int | bytes | list[Value] | dict[Key, Value]
type Encodable = int | bytes | str | list[Encodable] | tuple[Encodable, ...] | dict[Key, Encodable]


class BencodeError(ValueError):
    """A bencoded value is malformed or exceeds a configured limit."""


@dataclass(slots=True)
class _Frame:
    value: list[Value] | dict[Key, Value]
    key: Key | None = None
    value_start: int = 0


def _byte_string(data: bytes, start: int, max_digits: int) -> tuple[bytes, int]:
    # The prefix cannot represent a length greater than the entire input.
    colon = data.find(b":", start, start + max_digits + 1)
    if colon < 0:
        raise BencodeError("Invalid byte string length")
    digits = data[start:colon]
    if not digits.isdigit() or (len(digits) > 1 and digits.startswith(b"0")):
        raise BencodeError("Invalid byte string length")
    end = colon + 1 + int(digits)
    if end > len(data):
        raise BencodeError("Truncated byte string")
    return data[colon + 1:end], end


def _integer(data: bytes, start: int) -> tuple[int, int]:
    end = data.find(b"e", start, start + _MAX_INTEGER_DIGITS + 2)
    if end < 0:
        raise BencodeError("Unterminated or oversized integer")
    token = data[start:end]
    digits = token.removeprefix(b"-")
    if not digits.isdigit() or len(digits) > _MAX_INTEGER_DIGITS:
        raise BencodeError("Invalid integer")
    if digits.startswith(b"0") and token != b"0":
        raise BencodeError("Noncanonical zero or leading zero in integer")
    try:
        return int(token), end + 1
    except ValueError as exc:
        raise BencodeError("Integer exceeds the interpreter's conversion limit") from exc


def decode_with_span(
    data: bytes,
    key: Key | None,
    *,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_size: int = DEFAULT_MAX_SIZE,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> tuple[Value, tuple[int, int] | None]:
    """Decode and return the half-open byte span of a top-level dictionary value."""
    if max_size < 0 or max_depth < 0 or max_items < 0:
        raise BencodeError("Size, depth, and item limits must be non-negative")
    if len(data) > max_size:
        raise BencodeError("Bencoded input exceeds the size limit")
    max_length_digits = len(str(len(data)))
    if isinstance(key, bytes):
        key = _decode_key(key)
    span = None
    stack: list[_Frame] = []
    index = 0
    items = 0
    while index < len(data):
        token = data[index]
        frame = stack[-1] if stack else None
        if token != ord("e"):
            # Short tokens can allocate much more memory than their encoded size.
            items += 1
            if items > max_items:
                raise BencodeError("Bencoded input exceeds the item limit")
        if token == ord("e") and frame is not None:
            if frame.key is not None:
                raise BencodeError("Dictionary key has no value")
            value: Value = stack.pop().value
            index += 1
        elif frame is not None and isinstance(frame.value, dict) and frame.key is None:
            raw_key, index = _byte_string(data, index, max_length_digits)
            frame.key = _decode_key(raw_key)
            if frame.key in frame.value:
                raise BencodeError("Duplicate dictionary key")
            frame.value_start = index
            continue
        elif token in (ord("l"), ord("d")):
            if len(stack) >= max_depth:
                raise BencodeError("Bencoded input exceeds the nesting limit")
            stack.append(_Frame([] if token == ord("l") else {}))
            index += 1
            continue
        elif token == ord("i"):
            value, index = _integer(data, index + 1)
        elif ord("0") <= token <= ord("9"):
            value, index = _byte_string(data, index, max_length_digits)
        else:
            raise BencodeError(f"Invalid bencode token at byte {index}")

        if not stack:
            if index != len(data):
                raise BencodeError("Trailing bytes after bencoded value")
            return value, span
        parent = stack[-1]
        if isinstance(parent.value, list):
            parent.value.append(value)
        else:
            assert parent.key is not None
            if len(stack) == 1 and parent.key == key:
                span = (parent.value_start, index)
            parent.value[parent.key] = value
            parent.key = None

    raise BencodeError("Empty input or truncated bencoded value")


def _decode_key(key: bytes) -> Key:
    try:
        return key.decode("utf-8")
    except UnicodeDecodeError:
        return key


def decode(
    data: bytes,
    *,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_size: int = DEFAULT_MAX_SIZE,
    max_items: int = DEFAULT_MAX_ITEMS,
) -> Value:
    """Decode one value, decoding UTF-8 dictionary keys and preserving byte values.

    The depth limit counts open containers. The item limit counts containers,
    scalars, and keys. Dictionary key order is unrestricted and keys must be unique.
    """
    return decode_with_span(
        data, None, max_depth=max_depth, max_size=max_size, max_items=max_items
    )[0]


def _as_bytes(value: Key) -> bytes:
    if isinstance(value, str):
        try:
            return value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise BencodeError("String cannot be encoded as UTF-8") from exc
    if isinstance(value, bytes):
        return value
    raise BencodeError("Dictionary keys must be bytes or strings")


def encode(value: Encodable) -> bytes:
    """Encode a value with dictionary keys sorted by their raw bytes."""
    output = bytearray()

    def write_string(raw: bytes) -> None:
        output.extend(str(len(raw)).encode("ascii"))
        output.extend(b":")
        output.extend(raw)

    def write(item: Encodable, depth: int) -> None:
        if type(item) is int:
            try:
                token = str(item).encode("ascii")
            except ValueError as exc:
                raise BencodeError("Integer exceeds the conversion limit") from exc
            if len(token.removeprefix(b"-")) > _MAX_INTEGER_DIGITS:
                raise BencodeError("Integer exceeds the encoding limit")
            output.extend(b"i" + token + b"e")
        elif isinstance(item, (bytes, str)):
            write_string(_as_bytes(item))
        elif isinstance(item, (list, tuple, dict)):
            if depth >= DEFAULT_MAX_DEPTH:
                raise BencodeError("Bencoded value exceeds the nesting limit")
            if isinstance(item, dict):
                entries = [(_as_bytes(key), child) for key, child in item.items()]
                entries.sort(key=lambda entry: entry[0])
                previous_key = None
                output.extend(b"d")
                for key, child in entries:
                    if key == previous_key:
                        raise BencodeError("Duplicate encoded dictionary key")
                    previous_key = key
                    write_string(key)
                    write(child, depth + 1)
            else:
                output.extend(b"l")
                for child in item:
                    write(child, depth + 1)
            output.extend(b"e")
        else:
            raise BencodeError(f"Unsupported bencode value type: {type(item).__name__}")

    write(value, 0)
    return bytes(output)


bdecode = decode
bencode = encode
