import errno
import json
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from tools.pm_attempts import Attempts


NOT_TRUE = (False, None, 1, "yes")


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "attempts"
    path.mkdir(mode=0o700)
    return path


def check_new(root, aid, *previous):
    assert isinstance(aid, str) and re.fullmatch("[0-9a-f]{32}", aid)
    assert aid not in previous
    assert not list((root / aid / "output").iterdir())
    assert Attempts(root).receipt(aid) is None
    return aid


def begin(root, *previous):
    return check_new(root, Attempts(root).begin("case", "rev", True), *previous)


def result(root, aid):
    return root / aid / "output" / "result.json"


def payload(aid, value="ok"):
    return json.dumps({"attempt": aid, "value": value}, ensure_ascii=False).encode()


def ready(root):
    aid = begin(root)
    result(root, aid).write_bytes(payload(aid))
    return aid


def blocked(root):
    store = Attempts(root)
    for case in ("case", "other"):
        assert store.begin(case, "rev", True) is None
        assert store.begin(case, "rev2", True) is None


def check_held(root, aid, *previous, restart=False):
    store = Attempts(root)
    blocked(root)
    assert store.stop(aid) is False
    blocked(root)
    for ended in NOT_TRUE:
        assert store.confirm(aid, ended) is False
        blocked(root)
    assert Attempts(root).finish(aid, True, 0, True) is False
    assert store.receipt(aid) is None
    blocked(root)
    assert store.confirm(aid, True) is True
    assert Attempts(root).confirm(aid, True) is False
    if restart:
        assert Attempts(root).recover() is None
    check_new(root, Attempts(root).begin("case", "rev2", True), aid, *previous)


def race(root, first, second):
    barrier = Barrier(2, timeout=10)

    def run(action):
        store = Attempts(root)
        barrier.wait()
        return action(store)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return tuple(pool.map(run, (first, second)))


def test_admission_and_retry(root):
    store = Attempts(root)
    for bad in ("", None, 1):
        assert store.begin(bad, "rev", True) is None
        assert store.begin("case", bad, True) is None
    for allowed in NOT_TRUE:
        assert store.begin("case", "rev", allowed) is None
    seen = set()
    for i in range(4):
        aid = check_new(root, store.begin("case", "rev", True), *seen)
        seen.add(aid)
        assert store.stop(aid) is True
        assert store.confirm(aid, True) is True
        if i == 1:
            store = Attempts(root)
            assert store.recover() is None


def test_contention(root):
    Attempts(root)
    a, b = race(root, lambda s: s.begin("case", "rev", True),
                lambda s: s.begin("other", "rev", True))
    assert (a is None) != (b is None)
    aid = check_new(root, b if a is None else a)
    blocked(root)
    result(root, aid).write_bytes(payload(aid))
    assert Attempts(root).finish(aid, True, 0, True) is True
    check_new(root, Attempts(root).begin("case", "rev2", True), aid)


def test_duplicate_receipt(root):
    aid = begin(root)
    path = result(root, aid)
    original = b"  " + payload(aid, "成功") + b"\n"
    path.write_bytes(original)

    def finish(store):
        return store.finish(aid, True, 0, True)

    a, b = race(root, finish, finish)
    assert (a is True and b is False) or (b is True and a is False)
    store = Attempts(root)
    saved = store.receipt(aid)
    assert isinstance(saved, bytes) and saved == original
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    path.write_bytes(payload(aid))
    assert finish(store) is False
    assert store.receipt(aid) == original
    reopened = Attempts(root)
    assert reopened.receipt(aid) == original
    assert reopened.recover() is None
    assert reopened.receipt(aid) == original
    second = begin(root, aid)
    assert reopened.receipt(aid) == original
    retry = payload(second, "retry")
    result(root, second).write_bytes(retry)
    assert reopened.finish(second, True, 0, True) is True
    restarted = Attempts(root)
    assert restarted.recover() is None
    assert restarted.receipt(aid) == original
    assert restarted.receipt(second) == retry


def test_timeout_stops_before_termination(root):
    aid = ready(root)
    assert Attempts(root).stop(aid) is True
    check_held(root, aid)


def test_stop_races_finish(root):
    aid = ready(root)
    stopped, finished = race(root, lambda s: s.stop(aid),
                             lambda s: s.finish(aid, True, 0, True))
    if stopped is True:
        assert finished is False
        check_held(root, aid)
    else:
        assert stopped is False and finished is True
        assert Attempts(root).receipt(aid) == payload(aid)
        begin(root, aid)


@pytest.mark.parametrize("stopped", [False, True])
def test_restart(root, stopped):
    assert Attempts(root).recover() is None
    assert Attempts(root).recover() is None
    aid = ready(root)
    if stopped:
        assert Attempts(root).stop(aid) is True
    assert Attempts(root).recover() == aid
    assert Attempts(root).recover() == aid
    check_held(root, aid, restart=True)


@pytest.mark.parametrize("ended", NOT_TRUE)
@pytest.mark.parametrize("code", [0, 1])
def test_unknown_termination(root, ended, code):
    aid = ready(root)
    assert Attempts(root).finish(aid, ended, code, True) is False
    check_held(root, aid)


@pytest.mark.parametrize("held", [False, True])
def test_wrong_id(root, held):
    store = Attempts(root)
    old = ready(root)
    assert store.stop(old) is True
    assert store.confirm(old, True) is True
    aid = begin(root, old)
    result(root, aid).write_bytes(payload(aid))
    if held:
        assert store.stop(aid) is True
    unknown = next(c * 32 for c in "abc" if c * 32 not in (old, aid))
    for wrong in (unknown, old):
        assert store.stop(wrong) is False
        assert store.confirm(wrong, True) is False
        assert store.finish(wrong, True, 0, True) is False
        assert store.receipt(wrong) is None
        blocked(root)
    if held:
        check_held(root, aid, old)
    else:
        assert store.finish(aid, True, 0, True) is True


def test_confirm_active(root):
    aid = ready(root)
    store = Attempts(root)
    assert store.confirm(aid, True) is False
    blocked(root)
    assert store.finish(aid, True, 0, True) is True


def rejected(root, aid, code=0, authorized=True):
    store = Attempts(root)
    assert store.finish(aid, True, code, authorized) is False
    assert store.receipt(aid) is None
    new = begin(root, aid)
    path = result(root, aid)
    if path.parent.exists():
        shutil.rmtree(path.parent)
    path.parent.mkdir(parents=True)
    path.write_bytes(payload(aid))
    assert store.finish(aid, True, 0, True) is False
    assert store.receipt(aid) is None
    result(root, new).write_bytes(payload(new))
    assert store.finish(new, True, 0, True) is True


@pytest.mark.parametrize("code", [1, -1, False, 0.0, "0", None])
def test_bad_exit(root, code):
    rejected(root, ready(root), code=code)


@pytest.mark.parametrize("authorized", NOT_TRUE)
def test_bad_authorization(root, authorized):
    rejected(root, ready(root), authorized=authorized)


@pytest.mark.parametrize("kind", [
    "missing", "misnamed", "empty", "directory", "extra-file", "extra-dir",
    "symlink", "hardlink",
])
def test_bad_layout(root, kind):
    aid = ready(root)
    path = result(root, aid)
    extra = path.with_name("extra")
    if kind == "missing":
        path.unlink()
    elif kind == "misnamed":
        path.rename(extra)
    elif kind == "empty":
        path.write_bytes(b"")
    elif kind == "directory":
        path.unlink()
        path.mkdir()
    elif kind == "extra-file":
        extra.touch()
    elif kind == "extra-dir":
        extra.mkdir()
    else:
        outside = root.parent / "outside"
        if kind == "symlink":
            path.rename(outside)
        try:
            if kind == "symlink":
                path.symlink_to(outside)
            else:
                outside.hardlink_to(path)
        except OSError as exc:
            if exc.errno in (errno.EPERM, errno.ENOSYS, errno.ENOTSUP) or getattr(
                exc, "winerror", None
            ) in (1, 50, 1314):
                pytest.skip(str(exc))
            raise
    rejected(root, aid)


@pytest.mark.parametrize("raw", [
    b'{"attempt":"ID","value":"o\xffk"}',
    b'{"attempt":"ID","value":"ok",}',
    b'{"attempt":"ID","value":"ok"}{}',
    b'[{"attempt":"ID","value":"ok"}]',
    b'{"attempt":"ID"}',
    b'{"value":"ok"}',
    b'{"attempt":"ID","value":"ok","extra":1}',
    b'{"attempt":"ID","attempt":"ID","value":"ok"}',
    b'{"attempt":"ID","value":"ok","value":"ok"}',
    b'{"attempt":"ID","value":""}',
    b'{"attempt":"ID","value":1}',
])
def test_bad_json(root, raw):
    aid = begin(root)
    result(root, aid).write_bytes(raw.replace(b"ID", aid.encode()))
    rejected(root, aid)


def test_utf16_json(root):
    aid = begin(root)
    result(root, aid).write_bytes(payload(aid).decode().encode("utf-16"))
    rejected(root, aid)


def test_mismatched_attempt(root):
    aid = begin(root)
    other = ("1" if aid[0] == "0" else "0") + aid[1:]
    result(root, aid).write_bytes(payload(other))
    rejected(root, aid)


@pytest.mark.parametrize("size", [16384, 16385])
def test_encoded_size(root, size):
    aid = begin(root)
    data = payload(aid, "é" + "x" * (size - len(payload(aid, "é"))))
    assert len(data) == size
    result(root, aid).write_bytes(data)
    if size == 16384:
        store = Attempts(root)
        assert store.finish(aid, True, 0, True) is True
        assert store.receipt(aid) == data
    else:
        rejected(root, aid)
