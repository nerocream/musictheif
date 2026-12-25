"""Offline source checks. Run from a Git checkout with Python 3.11 or newer.

Inspect both the index and the checked-out files. No imports from the project,
no external Python packages and no network requests are required.
"""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
LOCK = "packaging/public.lock.json"
CONFIG = {"config/components.json", "config/downloads.json", "config/installed.txt", "config/ui.txt"}
REQUIRED = CONFIG | {
    "README.md", "LICENSE", ".gitignore", ".gitattributes", "THIRD_PARTY.md",
    "一键安装.cmd", "scripts/cpu.txt", "scripts/install_windows.py", "scripts/start_windows.py",
    "scripts/zip_duet.py", "scripts/components.py",
    "scripts/check_source.py", "app/gui.py", "app/pipeline.py", "app/worker.py",
    "app/ui/main.py", "app/engine.py", "app/product.py", "packaging/build.py",
    "packaging/release.py", "packaging/release_audit.py", "packaging/NOTICE.txt", LOCK,
}
IMAGES = {"docs/home.png": b"\x89PNG\r\n\x1a\n", "packaging/icon.ico": b"\0\0\1\0"}
LIMIT = 4 * 1024 * 1024
TOKEN = re.compile(
    rb"(?<![0-9A-Za-z])(?:sk-(?:proj-|svcacct-|ant-)?[A-Za-z0-9_-]{20,}|"
    rb"gh[pousr]_[A-Za-z0-9_]{30,}|github_pat_[A-Za-z0-9_]{35,}|"
    rb"hf_[A-Za-z0-9]{28,}|AKIA[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{35}|xox[baprs]-[\w-]{22,})"
    rb"|-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
)
ASSIGNED = re.compile(
    r"""(?ix)(?:authorization[ \t]*:[ \t]*bearer[ \t]+|"""
    r"""(?:api[-_]?key|password|access_token|refresh_token|client_secret|secret_key)"""
    r"""["']?\s*[:=]\s*["'])([a-z0-9_.+/\-=]{12,})"""
)
PROFILE = re.compile(
    r"""(?i)(?:[a-z]:[\\/]+(?:users|documents and settings)|/users|/home)[\\/]+(?!\[\^)([^\\/<>"'\r\n]+)"""
)
LINK = re.compile(
    r"""(?im)(?:\]\(\s*|^\s*\[[^\]]+\]:\s*|<(?:img|a)\b[^>]*?\b(?:src|href)=["'])"""
    r"""(?:<([^>]+)>|([^\s)"'<>]+))"""
)


class AuditError(ValueError):
    """Safe message for reports on untrusted source files."""


def allowed(name):
    parts = name.split("/")
    if any(p in ("", ".", "..", "__pycache__") or p.endswith((" ", ".")) for p in parts):
        return False
    if re.search(r"[:\\\x00-\x1f]", name):
        return False
    if name in CONFIG | IMAGES.keys() | {
        "LICENSE", ".gitignore", ".gitattributes", "models/PianoLite/README.md", "requirements.txt",
        "models/DuET/LICENSE-MODEL", "tools/PianoVid-R/LICENSE",
        "一键安装.cmd", "scripts/cpu.txt",
    }:
        return True
    if any(p.startswith(".") for p in parts[1:]):
        return False
    ext = PurePosixPath(name).suffix
    if len(parts) == 1:
        return ext == ".md" and not name.startswith(".")
    if name.startswith("packaging/licenses/"):
        return ext in {".md", ".txt"}
    if parts[0] == "packaging":
        return (len(parts) == 2 and ext == ".py") or name in {
            LOCK, "packaging/NOTICE.txt", "packaging/release-notes.txt", "packaging/shipu.iss",
            "packaging/app.manifest", "packaging/launcher.cs", "packaging/ffmpeg/build.sh",
            "packaging/ffmpeg/component.json", "packaging/ffmpeg/SOURCE.txt",
        }
    return ext in {
        "app": {".py", ".svg"}, "tests": {".py"}, "scripts": {".py", ".ps1", ".sh"},
        "docs": {".md"}, ".github": {".md", ".yaml", ".yml"},
    }.get(parts[0], ())


def git(*args, data=None):
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="")
    return subprocess.run(["git", *args], cwd=ROOT, env=env, input=data, capture_output=True,
                          check=True, timeout=60).stdout


def tracked():
    if git("rev-parse", "--show-prefix").strip():
        raise AuditError("Run this script from its own source repository")
    result = {}
    for row in git("ls-files", "--stage", "-z").split(b"\0"):
        if not row:
            continue
        meta, raw = row.split(b"\t", 1)
        mode, oid, stage = meta.split()
        name = raw.decode("utf-8")
        if mode not in (b"100644", b"100755") or stage != b"0" or not allowed(name):
            # A rejected file name might itself hold private data.
            raise AuditError("Disallowed Git entry #" + hashlib.sha256(raw).hexdigest()[:12])
        result[name] = oid
    missing = REQUIRED - result.keys()
    if missing:
        raise AuditError("Missing tracked files: " + ", ".join(sorted(missing)))
    return result


def index_files(entries):
    ids = b"".join(oid + b"\n" for oid in entries.values())
    sizes = git("cat-file", "--batch-check=%(objectsize)", data=ids).splitlines()
    if len(sizes) != len(entries) or any(int(n) > LIMIT for n in sizes):
        raise AuditError("Missing or oversized Git object")
    data = git("cat-file", "--batch", data=ids)
    offset = 0
    for (name, oid), size in zip(entries.items(), sizes):
        header = oid + b" blob " + size + b"\n"
        if not data.startswith(header, offset):
            raise AuditError("Invalid Git object")
        start = offset + len(header)
        offset = start + int(size) + 1
        yield name, data[start:offset - 1]


def working_files(entries):
    for name in entries:
        path = ROOT
        for part in name.split("/"):
            path = path / part
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise AuditError("Linked working tree entry")
        if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
            raise AuditError("Unexpected or oversized working tree entry")
        yield name, path.read_bytes()


def privacy(name, value):
    if TOKEN.search(value.encode("utf-8", errors="replace")):
        raise AuditError("Possible token or private key")
    for match in PROFILE.finditer(value):
        if (name, match[1]) not in {("tests/test_release_privacy.py", "Sample"),
                                   ("tests/test_release_runtime.py", "local-fixture")}:
            raise AuditError("Possible local user path")
    for match in ASSIGNED.finditer(value):
        # Exempt only the individual dummy values used by the redaction tests.
        if name == "tests/test_release_runtime.py" and match[1] == "local-fixture":
            continue
        if name == "tests/test_release_privacy.py" and hashlib.sha256(match[1].encode()).hexdigest().startswith("2fda823ec372e108"):
            continue
        raise AuditError("Possible hard-coded credential")


def inspect_file(name, raw):
    if name in IMAGES:
        if not raw.startswith(IMAGES[name]) or TOKEN.search(raw):
            raise AuditError("Invalid image or embedded credential")
        privacy(name, raw.decode("utf-8", errors="ignore"))
        return
    text = raw.decode("utf-8-sig")
    if re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f]", text):
        raise AuditError("Unexpected binary content")
    privacy(name, unquote(text))
    if name.endswith(".json"):
        json.loads(text)
    if name.endswith(".py"):
        # Inspect escaped and adjacent string literals without importing the file.
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
                value = node.value
                if isinstance(value, bytes):
                    value = value.decode("utf-8", errors="replace")
                privacy(name, unquote(value))


def check_links(files):
    readme = files["README.md"].decode("utf-8-sig")
    for match in LINK.finditer(readme):
        parsed = urlsplit(match[1] or match[2])
        if parsed.scheme in ("http", "https", "mailto") or not parsed.path:
            continue
        path = PurePosixPath(unquote(parsed.path)).as_posix()
        if parsed.scheme or parsed.netloc or not (path == "." or path in files or
                                                 any(f.startswith(path + "/") for f in files)):
            line = readme.count("\n", 0, match.start()) + 1
            raise AuditError(f"Unresolved README link on line {line}")


def check_lock(files):
    lock = json.loads(files[LOCK].decode("utf-8-sig"))
    # Match packaging/release_audit.py Audit.inventory byte-for-byte.
    rows = sorted((name, len(data), hashlib.sha256(data).hexdigest())
                  for name, data in files.items() if name.startswith("app/"))
    encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    group = dict(files=len(rows), bytes=sum(n for _, n, _ in rows), sha256=hashlib.sha256(encoded).hexdigest())
    if group != lock["groups"]["app"]:
        raise AuditError("App differs from the reviewed release lock")
    tree = ast.parse(files["packaging/release.py"])
    inputs = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == "INPUTS" for t in node.targets))
    hashes = {name: hashlib.sha256(files["packaging/" + name]).hexdigest() for name in inputs}
    if not inputs or hashes != lock["inputs"]:
        raise AuditError("Packaging inputs differ from the reviewed release lock")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--locked", action="store_true", help="Also verify the reviewed release hashes")
    args = parser.parse_args()
    where = "Git inventory"
    try:
        entries = tracked()
        for label, source in (("index", index_files), ("working tree", working_files)):
            where = label
            files = dict(source(entries))
            for name, data in files.items():
                where = f"{label} / {name}"
                inspect_file(name, data)
            where = label
            check_links(files)
            if args.locked:
                check_lock(files)
    except (OSError, UnicodeError, SyntaxError, KeyError, TypeError, ValueError, StopIteration,
            RecursionError, subprocess.SubprocessError) as exc:
        # Never print source lines, credential matches, absolute paths or Git stderr.
        reason = str(exc) if isinstance(exc, AuditError) else type(exc).__name__
        print(f"FAIL {where}: {reason}", file=sys.stderr)
        return 1
    print(f"OK: {len(entries)} tracked files, index and working tree" + (", release lock" if args.locked else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
