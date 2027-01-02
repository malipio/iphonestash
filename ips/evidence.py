"""What `verify` records about files that differ from the backup's manifest (streamed-verify-spec.md, section 5).

Collects facts only; the PASS/FAIL rules are in checker.py. The report gets totals by group. File names are
personal, so they go only into the details file, which only the user can read.
"""
from __future__ import annotations

import collections
import os
import re
import time

COLUMNS = ("differs", "domain", "path", "extension", "file_id", "size_manifest", "size_on_disk", "size_decrypted",
           "compared", "padding", "modified_manifest", "changed_manifest", "created_manifest", "modified_on_disk",
           "created_on_disk")
MAX_GROUPS = 40
_EXTENSION = re.compile(r"\.(?=[a-z0-9]*[a-z])[a-z0-9]{1,12}$")     # one letter at least: ".48123456789" isn't a type


def domain_kind(domain: str) -> str:
    """"AppDomain-com.example.app" -> "AppDomain": which apps are installed is personal."""
    return (domain or "?").split("-", 1)[0]


def extension(path: str) -> str:
    """The file type, or "(none)" / "(other)" when the end of the name could be anything."""
    ext = os.path.splitext(path or "")[1].lower()
    return "(none)" if not ext else ext if _EXTENSION.fullmatch(ext) else "(other)"


def compared(size, disk, decrypted, padding) -> str:
    """Is the file larger or smaller than the manifest says? Without valid padding, only the encrypted
    size is known, which is 1 to 16 bytes larger than the contents."""
    if size is None or disk is None:
        return "?"
    if padding == "valid":
        actual, slack = decrypted, 0
    else:
        actual, slack = disk, 16 if padding != "not encrypted" else 0
    return "smaller" if actual < size else "larger" if actual > size + slack else "same size"


def _time(seconds) -> str:
    if seconds is None:                                 # gmtime(None) would be now
        return ""
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _cell(v) -> str:
    """One TSV cell: no tabs or line breaks, whatever the file is called."""
    if v is None:
        return ""
    return "".join(c if c.isprintable() else c.encode("unicode_escape", "backslashreplace").decode() for c in str(v))


class Evidence:
    def __init__(self):
        self.files = {}         # file ID -> what is known about it, for files that differ

    def add(self, what: str, fid: str, domain: str, path: str, meta=None, disk=None, local=None, **found) -> None:
        """The file differs in `what`. local: its path in the backup folder, for the times on disk."""
        rec = self.files.get(fid)
        if rec is None:
            meta = meta or {}
            rec = self.files[fid] = {
                "what": [], "domain": domain, "path": path, "size": meta.get("size"), "disk": disk, "decrypted": None,
                "padding": "unknown" if meta.get("key") or not meta else "not encrypted",
                "modified": meta.get("modified"), "changed": meta.get("changed"), "created": meta.get("created"),
                "disk_modified": None, "disk_created": None}
            if local:
                try:
                    st = os.stat(local)
                    rec["disk_modified"], rec["disk_created"] = st.st_mtime, getattr(st, "st_birthtime", None)
                except OSError:
                    pass
        rec["what"].append(what)
        rec.update(found)

    def note(self, fid: str, **found) -> None:
        """More about a file, if it's already known to differ."""
        if fid in self.files:
            self.files[fid].update(found)

    def groups(self) -> list:
        """[(count, description)], the largest first."""
        n = collections.Counter()
        for r in self.files.values():
            n[" · ".join((" + ".join(r["what"]), domain_kind(r["domain"]), extension(r["path"]),
                          compared(r["size"], r["disk"], r["decrypted"], r["padding"]),
                          r["padding"] if r["padding"] == "not encrypted" else f"padding {r['padding']}"))] += 1
        return sorted(((c, d) for d, c in n.items()), key=lambda g: (-g[0], g[1]))

    def report(self, out, details: str | None) -> None:
        """Totals by group into the report (out: a checker.Report), one line per file into the details file."""
        if not self.files:
            return
        groups = self.groups()
        out.info(f"{len(self.files)} files differ from the manifest, by what differs · kind of domain · extension · "
                 f"size compared with the manifest · encryption padding:")
        for count, text in groups[:MAX_GROUPS]:
            print(f"          {count:>7,}  {text}")
        if len(groups) > MAX_GROUPS:
            rest = groups[MAX_GROUPS:]
            print(f"          {sum(c for c, _ in rest):>7,}  in {len(rest)} smaller groups")
        if details:
            try:
                self.write_details(details)
                out.info(f"their names, sizes and times are in {details} (it names personal files: don't share it)")
            except OSError as e:
                out.info(f"could not write the list of these files ({e.strerror or type(e).__name__})")

    def write_details(self, path: str) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with open(fd, "w", encoding="utf-8", errors="backslashreplace") as f:
            os.fchmod(fd, 0o600)                        # also if the file was already there
            f.write("\t".join(COLUMNS) + "\n")
            for fid, r in sorted(self.files.items(), key=lambda x: (x[1]["what"], x[1]["domain"] or "")):
                f.write("\t".join(map(_cell, (
                    " + ".join(r["what"]), r["domain"], r["path"], extension(r["path"]), fid, r["size"], r["disk"],
                    r["decrypted"], compared(r["size"], r["disk"], r["decrypted"], r["padding"]), r["padding"],
                    _time(r["modified"]), _time(r["changed"]), _time(r["created"]), _time(r["disk_modified"]),
                    _time(r["disk_created"])))) + "\n")
