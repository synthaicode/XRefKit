"""Check each independent trusted startup reference before Core acquisition."""
from hashlib import sha256
from types import SimpleNamespace

import pytest

from xrefkit_openai_runtime import desktop_launcher


@pytest.mark.parametrize("valid_digest, valid_xid", [(False, True), (True, False)])
def test_bundled_reference_requires_both_digest_and_xid(tmp_path, valid_digest, valid_xid):
    contract = tmp_path / "startup.md"
    xid = "C3A1F78D9B22" if valid_xid else "000000000000"
    contract.write_bytes(f"<!-- xid: {xid} -->\n".encode())
    actual_hash = sha256(contract.read_bytes()).hexdigest()
    args = SimpleNamespace(core_startup_file=contract,
                           core_startup_sha256=actual_hash if valid_digest else "0" * 64)
    with pytest.raises(desktop_launcher.StartupContractMismatch):
        desktop_launcher._core_startup(args, lambda: False)
