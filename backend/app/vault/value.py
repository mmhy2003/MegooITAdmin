"""A secret's value in memory. It prints as *** and refuses to be pickled, copied or put in JSON, so it cannot leak
through a log line, a repr in a traceback, an exception or a cache. Python cannot wipe memory: this stops accidents,
not a memory dump."""

import hmac

MASK = "***"


class SecretValue:
    __slots__ = ("_data",)

    def __init__(self, data: bytes) -> None:
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("a SecretValue holds bytes")
        self._data = bytes(data)

    def reveal(self) -> bytes:
        return self._data

    def __len__(self) -> int:
        return len(self._data)

    def __str__(self) -> str:
        return MASK

    def __repr__(self) -> str:
        return f"SecretValue({MASK})"

    def __format__(self, spec: str) -> str:
        return MASK

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SecretValue) and hmac.compare_digest(self._data, other._data)

    __hash__ = None  # type: ignore[assignment]

    def __reduce_ex__(self, protocol):
        raise TypeError("a SecretValue cannot be pickled")

    def __copy__(self):
        raise TypeError("a SecretValue cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("a SecretValue cannot be copied")

    def __getstate__(self):
        raise TypeError("a SecretValue has no state to read")
