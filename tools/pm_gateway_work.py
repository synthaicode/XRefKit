"""Closed Desktop work plans. Test code requires an isolated, trusted host."""

import ast
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess
import sys
import tempfile

from tools import pm_chat as chat, pm_collection_audit, pm_fixed_review as fixed
from tools.pm_chat import _require as require


def temp_root(home, repo):
    base = Path(tempfile.gettempdir())
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        # Check the original path before expansion can hide an unsafe component.
        require(base.is_absolute() and len(base.drive) == 2 and ".." not in base.parts)
        chat._directory(Path(base.anchor))
        require(all(":" not in p and not p.endswith((" ", ".")) for p in base.parts[1:]))
        for part in (*reversed(base.parents), base):
            info = part.lstat()
            require(stat.S_ISDIR(info.st_mode) and
                    not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        expand = ctypes.WinDLL("kernel32", use_last_error=True).GetLongPathNameW
        expand.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
        expand.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32768)
        require(0 < expand(str(base), buffer, len(buffer)) < len(buffer))
        expanded = Path(buffer.value)
        require(expanded.samefile(base))
        base = expanded
    chat._directory(base)
    require(not any(base.is_relative_to(p) for p in (repo, home)))
    return base


def environment():
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR")
           if k in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file",
               GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0",
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def _git(repo, *args, input_bytes=None):
    return subprocess.run(["git", "--literal-pathspecs", *args], cwd=repo, env=environment(),
                          stdin=subprocess.DEVNULL if input_bytes is None else None,
                          input=input_bytes, capture_output=True, check=True,
                          timeout=60).stdout


def checkout(repo, revision):
    require(Path(_git(repo, "rev-parse", "--show-toplevel").decode().rstrip("\r\n")) == repo)
    require(_git(repo, "rev-parse", "HEAD").strip() == revision.encode())
    records = _git(repo, "ls-tree", "-rz", revision).decode().split("\0")[:-1]
    require(all(r.startswith(("100644 blob ", "100755 blob ")) for r in records))
    # Escape literal brackets only for inventory validation. Escape the marker
    # too so distinct prefixes stay distinct under the shared casefold check.
    escapes = str.maketrans({"%": "%0", "[": "%1", "]": "%2"})
    fixed._check_names(r.split("\t", 1)[1].translate(escapes) for r in records)


def _path(name):
    fixed._check_names([name])
    require(all(not PureWindowsPath(p).is_reserved() and not p.startswith(("-", "@"))
                for p in name.split("/")))
    return Path(name)


def blob(repo, revision, name):
    path = repo / _path(name)
    chat._directory(path.parent)
    chat._file(path)
    row = _git(repo, "ls-tree", "-z", revision, "--", name).decode()
    meta, actual = row.split("\t", 1)
    require(actual == name + "\0" and meta.startswith(("100644 blob ", "100755 blob ")))
    return _git(repo, "cat-file", "blob", meta.split()[2])


def digest(data):
    return sha256(data).hexdigest()


_MIB = 1024 * 1024


def _snapshot(repo, revision, files):
    require(type(files) is dict and 1 <= len(files) <= 12)
    fixed._check_names(files)
    for name in files:
        require(_path(name).suffix in (".md", ".py", ".html", ".toml"))

    # Bound the entire batch before requesting any contents. Only object IDs
    # from the literal tree lookup enter the line-oriented cat-file protocol.
    tree = _git(repo, "ls-tree", "-lz", revision, "--", *files)
    entries = {}
    for record in tree.decode().split("\0")[:-1]:
        meta, name = record.split("\t", 1)
        mode, kind, oid, size = meta.split()
        require(name in files and name not in entries and mode in ("100644", "100755")
                and kind == "blob" and 0 <= int(size) <= _MIB)
        entries[name] = (oid, int(size))
    fixed._exact(entries, files)
    request = "".join(oid + "\n" for oid, _ in entries.values())
    stream = BytesIO(_git(repo, "cat-file", "--batch", input_bytes=request.encode()))
    snapshot = []
    for name, (oid, size) in entries.items():
        require(stream.readline() == f"{oid} blob {size}\n".encode())
        original = stream.read(size)
        require(stream.read(1) == b"\n" and digest(original) == files[name])
        path = repo / name
        chat._directory(path.parent)
        chat._file(path)
        with path.open("rb") as source:
            info = os.fstat(source.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= _MIB)
            require(os.path.samestat(info, path.lstat()))
            data = source.read(_MIB + 1)
        require(len(data) == info.st_size and b"\0" not in data)
        snapshot.append((dict(path=name, blob=oid, sha256=digest(data), changed=data != original),
                         data))
    require(not stream.read())
    return snapshot


class _Headings(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = []
        self.tag = None

    def handle_starttag(self, tag, attrs):
        if re.fullmatch("h[1-6]", tag):
            self.tag, self.line, self.parts = tag, self.getpos()[0], []

    def handle_data(self, data):
        if self.tag:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == self.tag:
            self.items.append([self.line, "".join(self.parts).strip()])
            self.tag = None


def _outline(suffix, text, lines):
    if suffix == ".py":
        functions = (ast.FunctionDef, ast.AsyncFunctionDef)
        for node in ast.parse(text.removeprefix("\ufeff")).body:
            if isinstance(node, functions + (ast.ClassDef,)):
                yield [node.lineno, node.name]
            if isinstance(node, ast.ClassDef):
                for method in node.body:
                    if isinstance(method, functions):
                        yield [method.lineno, f"{node.name}.{method.name}"]
    elif suffix == ".html":
        parser = _Headings()
        parser.feed(text)
        parser.close()
        yield from parser.items
    else:
        for number, line in enumerate(lines, 1):
            if suffix == ".md":
                match = re.fullmatch(r" {0,3}#{1,6}[ \t](.*)", line)
                if match:
                    title = match[1].strip()
                    prefix = title.rstrip("#")
                    if not prefix or prefix.endswith((" ", "\t")):
                        title = prefix.rstrip()
                    yield [number, title]
            else:
                match = re.fullmatch(r"\s*\[(.+)\]\s*(?:#.*)?", line)
                if match:
                    section = match[1]
                    if section.startswith("[") and section.endswith("]"):
                        section = section[1:-1]
                    yield [number, section.strip()]


def _investigate(snapshot, revision, symbol):
    pattern = re.compile(r"\b" + re.escape(symbol) + r"\b") if symbol else None
    files = []
    for metadata, data in snapshot:
        text = data.decode().replace("\r\n", "\n").replace("\r", "\n")
        lines = text.split("\n")
        if not lines[-1]:
            lines.pop()
        outline = []
        count = 0
        for item in _outline(Path(metadata["path"]).suffix, text, lines):
            count += 1
            if count <= 60:
                outline.append(item)
        numbers = []
        matches = 0
        if pattern:
            for number, line in enumerate(lines, 1):
                if pattern.search(line):
                    matches += 1
                    if matches <= 120:
                        numbers.append(number)
        files.append(dict(metadata, lines=len(lines), outline=outline, omitted=count - len(outline),
                          line_numbers=numbers, matched_lines=matches,
                          omitted_matches=matches - len(numbers)))
    return dict(revision=revision, files=files)


def _document(home, name, create=False, preflight=False):
    relative = _path(name)
    require(relative.suffix in (".md", ".txt", ".rst"))
    parent = home
    for part in ("outputs", *relative.parts[:-1]):
        parent /= part
        if create:
            parent.mkdir(mode=0o700, exist_ok=True)
        if preflight and not os.path.lexists(parent):
            return None
        chat._directory(parent, private=True)
    return parent / relative.name


def validate(home, grant, body, *, preflight=False):
    plan = grant["plan"]
    kind = plan["kind"]
    fields = {"inspect": "path sha256", "investigate": "files symbol",
              "create": "path text", "test": "tests",
              "edit_test": "tests path sha256 before after"}
    fixed._exact(plan, ["kind", *fields[kind].split()])
    repo, revision = Path(grant["repo"]), grant["revision"]
    if kind == "investigate":
        symbol = plan["symbol"]
        require(type(symbol) is str and (not symbol or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", symbol)))
        return _snapshot(repo, revision, plan["files"])
    if kind == "create":
        name, text = plan["path"], plan["text"]
        require(_path(name).suffix in (".md", ".txt", ".rst") and name in body
                and type(text) is str and text.strip() and "\0" not in text and text in body)
        if preflight:
            target = _document(home, name, preflight=True)
            require(target is None or not os.path.lexists(target))
        return
    if kind in ("inspect", "edit_test"):
        name = plan["path"]
        data = blob(repo, revision, name)
        require(digest(data) == plan["sha256"])
        text = data.decode()
        if kind == "inspect":
            require(Path(name).suffix in (".md", ".txt", ".rst") and "\0" not in text)
            return data
        before, after = plan["before"], plan["after"]
        require(name.endswith(".py") and type(before) is str and before and text.count(before) == 1
                and type(after) is str and after != before and "\0" not in after)
    tests = plan["tests"]
    require(type(tests) is list and tests and len(set(tests)) == len(tests))
    for node in tests:
        require(re.fullmatch(r"tests/(?:[\w-]+/)*[\w-]+\.py(?:::[A-Za-z_]\w*){1,2}", node))
        file = node.split("::")[0]
        require(file != plan.get("path"))
        blob(repo, revision, file)
    if kind == "edit_test":
        return data


# Load the host's audit plugin before adding the disposable checkout to sys.path.
_PYTEST = """
import importlib.util, os, pytest, sys
spec = importlib.util.spec_from_file_location('audit', sys.argv[1])
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)
nodes = sys.argv[2:]
class Selection:
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtestloop(self, session):
        if sorted(i.nodeid for i in session.items) != sorted(nodes):
            pytest.exit('selection changed', returncode=4)
sys.path.insert(0, os.getcwd())
sys.exit(pytest.main(['-o', 'addopts=', '-p', 'no:cacheprovider', *nodes],
                     plugins=[audit, Selection()]))
"""


def _test(home, grant, original, authorize):
    plan, revision = grant["plan"], grant["revision"]
    repo = Path(grant["repo"])
    base = temp_root(home, repo)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        root = Path(tmp) / "repo"
        _git(Path(tmp), "clone", "--no-local", "--no-hardlinks", "-n", "--", str(repo), str(root))
        _git(root, "remote", "remove", "origin")
        _git(root, "checkout", "--detach", revision)
        checkout(root, revision)
        evidence = dict(tests=plan["tests"], revision=revision)
        if original is not None:
            target = root / plan["path"]
            chat._directory(target.parent)
            chat._file(target)
            require(target.read_bytes() == original)
            changed = original.decode().replace(plan["before"], plan["after"], 1).encode()
            target.write_bytes(changed)
            evidence.update(path=plan["path"], before=plan["sha256"], after=digest(changed))
        report = Path(tmp) / "phases.json"
        env = environment()
        env.update(HOME=tmp, USERPROFILE=tmp, TEMP=tmp, TMP=tmp, TMPDIR=tmp,
                   PM_AUDIT_EVIDENCE=str(report))
        require(authorize() is True)
        proc = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", _PYTEST,
                               str(Path(pm_collection_audit.__file__).resolve()), *plan["tests"]],
                              cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=300)
        chat._file(report)
        result = fixed._json(report.read_text(encoding="utf-8"))
        phases = result["phases"]
        require(not result["events"] and not result["selection"] and not result["deselected"]
                and sorted(result["nodeids"]) == sorted(plan["tests"]))
        fixed._exact(phases, plan["tests"])
        for stage in phases.values():
            require(stage["call"] in ("passed", "failed") and
                    stage == dict(setup="passed", call=stage["call"], teardown="passed"))
        failed = any(stage["call"] == "failed" for stage in phases.values())
        require(proc.returncode == int(failed))
        return ("fail" if failed else "pass"), dict(evidence, phases=phases)


def execute(home, grant, body, authorize):
    data = validate(home, grant, body)
    plan = grant["plan"]
    require(authorize() is True)
    if plan["kind"] == "investigate":
        return "pass", _investigate(data, grant["revision"], plan["symbol"])
    if plan["kind"] == "create":
        target = _document(home, plan["path"], create=True)
        data = plan["text"].encode()
        require(authorize() is True)
        with target.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    elif plan["kind"] != "inspect":
        return _test(home, grant, data, authorize)
    evidence = dict(path=plan["path"], sha256=digest(data), bytes=len(data),
                    lines=len(data.splitlines()))
    if plan["kind"] == "inspect":
        evidence["preview"] = data.decode()[:2000]
    return "pass", evidence


def verify_output(home, plan):
    if plan["kind"] == "create":
        path = _document(home, plan["path"])
        chat._file(path)
        require(path.read_bytes() == plan["text"].encode())
