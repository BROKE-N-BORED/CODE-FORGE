"""Curated model downloads (the Fyrn embed's pull replacement).

Models arrive three ways in the embedded app: they are already
on the PC (Forge's models folder, or an Ollama store the engine
discovers read-only), or they are downloaded from this curated
roster. There is no Ollama pull and no arbitrary-tag download:
a tag joins the download roster only with a Hugging Face
mapping that was verified live — the repo and exact filename
exist, and the file's published SHA-256 EQUALS the digest the
roster tag itself serves, so a download is provably the very
file the roster names, never a same-named substitute.

The 2026-11-25 live verification found NO byte-exact Hugging
Face file for any of the three roster tags (the evidence table
is in the embed build report), so CURATED_DOWNLOADS is empty
and every roster row in the Models window reads "not
available for download yet" until a mapping is verified and
added here. The downloader below is complete and tested; it
waits on data, not on code.

Downloads are resumable: bytes land in a ``.part`` file beside
the destination, a stopped or failed download keeps it, and
the next attempt asks the server for only the missing range.
A finished file is SHA-256-verified whenever the mapping
carries a hash; a mismatch is refused outright (the partial
is deleted — bytes that hash wrong can never become right by
appending). Every failure is one plain sentence with a next
step: offline, hash mismatch, disk full, cancelled.
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

HF_BASE = "https://huggingface.co"

# tag -> {"repo", "filename", "sha256", "size",
#         "extra_files": [{"filename", "sha256", "size",
#                          "save_as"}, ...]}
# Verified live against Hugging Face AND against the tag's own
# served digest before an entry may be added. Empty today —
# see the module docstring.
CURATED_DOWNLOADS: dict = {}

_CHUNK_BYTES = 256 * 1024


class DownloadError(RuntimeError):
    """One plain sentence about why a download did not land,
    with its next step. Never a traceback."""


class DownloadCancelled(Exception):
    """The owner stopped the download. The .part file stays
    where it is; downloading again resumes from it."""


def mapping_for(tag) -> dict | None:
    """The verified download mapping for a roster tag, or
    None when the tag has none (today: every tag)."""
    return CURATED_DOWNLOADS.get(str(tag or "").strip())


def filename_for_tag(tag) -> str:
    """The models-folder file name a tag's download lands
    under: the tag with every run of non-name characters
    folded to one underscore, plus .gguf. Deterministic, so a
    re-download finds the same file and the folder scan can
    hand the tag back (tag_for_filename)."""
    slug = re.sub(r"[^A-Za-z0-9]+", "_", str(tag or "")).strip("_")
    return f"{slug}.gguf"


def tag_for_filename(filename, tags=None) -> str | None:
    """The roster tag a models-folder file belongs to, when
    the file is one the downloader placed (its name is the
    tag's slug). `tags` defaults to the known roster: the
    seats base roster plus the download roster's own keys."""
    name = str(filename or "")
    if tags is None:
        tags = list(CURATED_DOWNLOADS)
        try:
            from .seats import BASE_ROSTER
            tags = list(BASE_ROSTER) + tags
        except Exception:
            pass
    for tag in tags:
        if filename_for_tag(tag) == name:
            return tag
    return None


def download_url(repo, filename) -> str:
    return f"{HF_BASE}/{repo}/resolve/main/{filename}"


def _sha256_of(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _finish(part, dest, expected_sha256) -> Path:
    """Verify a complete partial and rename it into place.
    A hash mismatch is refused outright and the partial is
    deleted — bytes that hash wrong can never become right
    by appending."""
    if expected_sha256:
        actual = _sha256_of(part)
        if actual.lower() != str(expected_sha256).lower():
            part.unlink(missing_ok=True)
            raise DownloadError(
                "The downloaded file does not match its "
                "published checksum, so it was refused: the "
                "wrong bytes never become the model. Download "
                "again; if it keeps happening, do not use the "
                "file.")
    os.replace(part, dest)
    return dest


def download_file(url, dest, expected_sha256=None,
                  expected_size=None, cancel_event=None,
                  progress_cb=None, urlopen=None) -> Path:
    """Download `url` to `dest`, resumably, and return dest.

    Bytes land in ``<dest>.part`` first; the finished file is
    renamed into place only after the size (when known) and
    the SHA-256 (when carried) check out. progress_cb(done,
    total) is called as bytes land — total is the server's
    full size when it states one, else the expected size,
    else None. Raises DownloadCancelled (the partial stays)
    or DownloadError (one plain sentence)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    open_url = urlopen or urllib.request.urlopen
    have = 0
    try:
        have = part.stat().st_size
    except OSError:
        have = 0
    # A partial that already holds the whole expected file is
    # not resumed — it is verified and finished below.
    if expected_size is not None and have > int(expected_size):
        part.unlink(missing_ok=True)
        have = 0
    if expected_size is not None and have == int(expected_size) \
            and have > 0:
        done = have
        if progress_cb is not None:
            progress_cb(done, int(expected_size))
        return _finish(part, dest, expected_sha256)
    headers = {}
    if have:
        headers["Range"] = f"bytes={have}-"
    request = urllib.request.Request(url, headers=headers)
    try:
        response = open_url(request, timeout=60)
    except urllib.error.HTTPError as exc:
        raise DownloadError(
            f"The download server answered HTTP {exc.code}. "
            "Check the connection and download again; it "
            "picks up where it left off.") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise DownloadError(
            "Could not reach the download server. This PC "
            "looks offline. Check the connection and download "
            "again; it picks up where it left off.") from exc
    with response:
        status = getattr(response, "status", None) or \
            getattr(response, "code", None) or 200
        if have and status != 206:
            # The server ignored the range and is sending the
            # whole file: start the partial over.
            have = 0
        total = expected_size
        length = None
        try:
            length = response.headers.get("Content-Length")
        except Exception:
            length = None
        if length is not None:
            try:
                length = int(length)
            except (TypeError, ValueError):
                length = None
        if length is not None:
            total = (have + length) if status == 206 else length
        done = have
        try:
            with open(part, "ab" if have else "wb") as fh:
                while True:
                    if cancel_event is not None \
                            and cancel_event.is_set():
                        raise DownloadCancelled()
                    chunk = response.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if progress_cb is not None:
                        progress_cb(done, total)
        except DownloadCancelled:
            raise
        except OSError as exc:
            if exc.errno == 28:  # ENOSPC
                raise DownloadError(
                    "The disk filled up during the download. "
                    "Free some space and download again; it "
                    "picks up where it left off.") from exc
            raise DownloadError(
                f"The download stopped partway ({exc}). "
                "Download again; it picks up where it left "
                "off.") from exc
    if expected_size is not None and done != int(expected_size):
        raise DownloadError(
            "The download ended early: fewer bytes arrived "
            "than the file holds. Download again; it picks up "
            "where it left off.")
    return _finish(part, dest, expected_sha256)


def download_model(tag, models_dir, cancel_event=None,
                   progress_cb=None, urlopen=None) -> list:
    """Download one roster tag's files into the models
    folder. Returns the list of landed paths (the model file
    first, then any extra files — a vision projector rides as
    an extra file under its own save_as name, beside the
    model, where the engine's projector matching finds it).
    A tag with no verified mapping is a plain refusal."""
    mapping = mapping_for(tag)
    if mapping is None:
        raise DownloadError(
            f"'{tag}' is not available for download yet: no "
            "verified source file is published for it. Models "
            "already on this PC still work as they are.")
    models_dir = Path(models_dir)
    landed = []
    main_dest = models_dir / filename_for_tag(tag)
    landed.append(download_file(
        download_url(mapping["repo"], mapping["filename"]),
        main_dest,
        expected_sha256=mapping.get("sha256"),
        expected_size=mapping.get("size"),
        cancel_event=cancel_event, progress_cb=progress_cb,
        urlopen=urlopen))
    for extra in mapping.get("extra_files") or []:
        landed.append(download_file(
            download_url(mapping["repo"], extra["filename"]),
            models_dir / extra["save_as"],
            expected_sha256=extra.get("sha256"),
            expected_size=extra.get("size"),
            cancel_event=cancel_event, progress_cb=progress_cb,
            urlopen=urlopen))
    return landed


def main(argv=None) -> int:
    """The command-line door (the same downloader the Models
    window runs, for a hand check): model_download.py <tag>
    <models folder>. Prints progress lines; exit 0 landed,
    1 refused or failed, 2 stopped."""
    import threading
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: model_download.py <tag> <models folder>")
        return 1
    tag, folder = args
    cancel = threading.Event()

    def _progress(done, total):
        if total:
            print(f"{done} of {total} bytes "
                  f"({100 * done // total}%)", flush=True)
        else:
            print(f"{done} bytes", flush=True)

    try:
        landed = download_model(tag, folder, cancel_event=cancel,
                                progress_cb=_progress)
    except DownloadCancelled:
        print("Download stopped. Download again to pick up "
              "where it left off.")
        return 2
    except DownloadError as exc:
        print(str(exc))
        return 1
    for path in landed:
        print(f"Downloaded: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
