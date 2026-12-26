"""The served form of preview material (#473): an accepted artifact read again and redacted, and the bounded diagnosis of
a failed recipe command. Read-only; `repos` cannot import `served`, so redaction happens here.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple, Optional, Sequence

from ..foundation.vocabulary import HOLDOUT_REDACTED
from ..repos.preview_files import CHANGED, accept_artifact, read_artifact
from ..verification.preview import Artifact
from ..verification.preview_material import (
    DIAGNOSTIC_MAX_BYTES, TEXT, TEXT_MAX_BYTES, ArtifactRef, MaterialRefused, private_markers, private_payload,
)
from .served import ServedLines, served_lines

OMITTED = "[output omitted]\n"


class ServedArtifact(NamedTuple):
    """``text`` for a text artifact, else the verified ``data`` of an image or download; never both."""

    ref: ArtifactRef
    text: Optional[str]
    data: Optional[bytes]
    redacted: bool
    truncated: bool


class Diagnostic(NamedTuple):
    text: str
    redacted: bool
    omitted: bool


def _redact(value: str | bytes, roots: Sequence[str], *, max_bytes: int, complete: bool = True) -> ServedLines:
    """`served_lines` with host paths and ``roots`` withheld; the whole text when a private marker still survives in
    a spelling the line policy does not read (escaped slashes, a path split over lines)."""
    markers = private_markers(roots)
    served = served_lines(value, markers, max_bytes=max_bytes, host_paths=True, complete=complete)
    if private_payload(served.text.encode("utf-8"), markers):
        return ServedLines(HOLDOUT_REDACTED, served.truncated, served.text.count("\n") + 1)
    return served


def serve_artifact(data_dir: Path, ref: ArtifactRef, *, roots: Sequence[str]) -> ServedArtifact:
    """What a reader of the accepted artifact gets; `MaterialRefused` once it no longer is the accepted file."""
    data = read_artifact(data_dir, ref, roots=roots)
    if ref.display != TEXT:
        return ServedArtifact(ref, None, data, False, False)
    served = _redact(data, (*roots, str(data_dir), str(data_dir.resolve())), max_bytes=TEXT_MAX_BYTES)
    return ServedArtifact(ref, served.text, None, served.withheld_lines > 0, served.truncated)


def serve_recorded(data_dir: Path, result_path: Path, kept: Artifact, *, roots: Sequence[str]) -> ServedArtifact:
    """`serve_artifact` of the artifact a preview's record names; `MaterialRefused` once it is not that same file."""
    ref = accept_artifact(data_dir, kept.path, result_path=result_path, roots=roots)
    if (ref.sha256, ref.size_bytes, ref.display, *ref.identity[-1]) != (
            kept.sha256, kept.size_bytes, kept.display, kept.device, kept.inode):
        raise MaterialRefused(CHANGED)
    return serve_artifact(data_dir, ref, roots=roots)


def serve_diagnostic(output: str | bytes, *, roots: Sequence[str], complete: bool = True, clipped: bool = False,
                     limit: int = DIAGNOSTIC_MAX_BYTES) -> Diagnostic:
    """The end of a failed command's output in at most ``limit`` bytes, `OMITTED` first when any was left out.
    Redacted before the cut. ``complete=False`` says ``output`` is a bounded prefix: its last line is withheld.
    ``clipped`` says the caller already left out whole lines before ``output``."""
    raw = output.encode("utf-8", "replace") if isinstance(output, str) else output
    served = _redact(raw, roots, max_bytes=(len(raw) + 1) * len(HOLDOUT_REDACTED) * 2, complete=complete)
    text = served.text.rstrip("\n")
    tail = text.encode("utf-8")
    whole_output = complete and not clipped
    if len(tail) <= limit - len(OMITTED) or (whole_output and len(tail) <= limit):
        return Diagnostic(text if whole_output else OMITTED + text, served.withheld_lines > 0, not whole_output)
    cut = tail[-(limit - len(OMITTED)):].decode("utf-8", "ignore")
    _partial, newline, whole = cut.partition("\n")
    return Diagnostic(OMITTED + (whole if newline else cut), served.withheld_lines > 0, True)
