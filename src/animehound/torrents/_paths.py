"""Path operations using the torrent client's conventions."""

import ntpath
import posixpath


def join_client_path(directory: str, name: str) -> str:
    # A Windows Web API can use either native separators or forward slashes.
    if directory.startswith("\\\\") or (ntpath.splitdrive(directory)[0] and "\\" in directory):
        return ntpath.join(directory, name.replace("/", "\\"))
    return posixpath.join(directory, name)
