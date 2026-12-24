"""Downloads that cannot trip over each other.

Every download writes to a temporary file of its own and is moved into place only
when it is complete. A second one started meanwhile, in this window or another,
therefore never sees or damages a half-written file.
"""

from __future__ import annotations

import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Callable, Iterator

import httpx

STALE = 86400          # a leftover of a crashed download


@contextmanager
def private_file(dest: Path) -> Iterator[IO[bytes]]:
    """A writable file that replaces ``dest`` when the block succeeds and disappears when it does not."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    for old in dest.parent.glob(f".{dest.name}.*.part"):
        try:
            if time.time() - old.stat().st_mtime > STALE:
                old.unlink()
        except OSError:
            pass
    fd, name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".part", dir=dest.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as fh:
            yield fh
        os.chmod(tmp, 0o644)
        tmp.replace(dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def save(response: httpx.Response, fh: IO[bytes], *, most: int, name: str,
         progress: Callable[[int, int | None], None] | None = None) -> int:
    """Stream a response into ``fh``. Refuses a failed, oversized or cut-off download."""
    response.raise_for_status()
    total = int(response.headers.get("content-length") or 0) or None
    done = 0
    for chunk in response.iter_bytes(1 << 20):
        done += len(chunk)
        if done > most:
            raise ValueError(f"{name} is larger than expected")
        fh.write(chunk)
        if progress:
            progress(done, total)
    # the length counts what was sent, which for a compressed answer is not what arrives here
    if total and "content-encoding" not in response.headers and done != total:
        raise ValueError(f"{name} was cut off after {done:,} of {total:,} bytes; try again")
    return done


__all__ = ["private_file", "save"]
