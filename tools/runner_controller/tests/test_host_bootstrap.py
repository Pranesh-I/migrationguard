import json
import os
import runpy
import sys
from pathlib import Path
from urllib.error import HTTPError

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "infra/deploy/bootstrap-environment.py"


@pytest.mark.skipif(os.name != "posix", reason="Host bootstrap uses Linux file permissions")
def test_interrupted_bootstrap_preserves_private_credentials_for_resume(
    tmp_path, monkeypatch, capsys,
):
    registered = {}
    fail = [True]

    class API:
        def __init__(self, origin):
            self.origin = origin

        def register(self, payload):
            if registered:
                raise HTTPError(self.origin, 409, "Conflict", None, None)
            registered.update(payload)

        def login(self, email, password):
            assert (email, password) == (registered["email"], registered["password"])

        def find(self, *args, **kwargs):
            return None

        def request(self, path, body=None, **kwargs):
            if path.endswith("/projects"):
                if fail[0]:
                    raise RuntimeError("Interrupted provisioning")
                return {"id": "project-fixture"}
            if path.endswith("/environments"):
                return {"id": "environment-fixture"}
            if path.endswith("/credentials"):
                return {"id": "credential-fixture", "token": "synthetic-bearer-fixture"}

    main = runpy.run_path(str(SCRIPT))["main"]
    monkeypatch.setitem(main.__globals__, "BrowserAPI", API)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    output = tmp_path / "identity.json"
    arguments = [str(SCRIPT), "--environment", "staging", "--output", str(output)]
    monkeypatch.setattr(sys, "argv", arguments)
    with pytest.raises(RuntimeError, match="Interrupted"):
        main()
    pending = output.with_suffix(".pending.json")
    assert not output.exists() and pending.stat().st_mode & 0o777 == 0o600
    assert json.loads(pending.read_text())["password"] == registered["password"]
    fail[0] = False
    monkeypatch.setattr(sys, "argv", arguments + ["--resume"])
    main()
    assert output.stat().st_mode & 0o777 == 0o600 and not pending.exists()
    assert json.loads(output.read_text())["runner"]["id"] == "credential-fixture"
    printed = capsys.readouterr().out
    assert registered["password"] not in printed and "synthetic-bearer-fixture" not in printed
    before = output.read_bytes()
    with pytest.raises(SystemExit):
        main()
    assert output.read_bytes() == before


@pytest.mark.skipif(os.name != "posix", reason="Host bootstrap uses Linux file permissions")
@pytest.mark.parametrize("damage", ["permissions", "environment"])
def test_resume_rejects_untrusted_or_wrong_environment_pending_identity(
    tmp_path, monkeypatch, damage,
):
    main = runpy.run_path(str(SCRIPT))["main"]
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    output = tmp_path / "identity.json"
    pending = output.with_suffix(".pending.json")
    pending.write_text(json.dumps({"origin": "https://production.migrationguard.test",
                                   "email": "operator-production@migrationguard.test",
                                   "org": "migrationguard-production"}))
    pending.chmod(0o644 if damage == "permissions" else 0o600)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--environment", "staging",
                                    "--output", str(output), "--resume"])
    with pytest.raises(SystemExit):
        main()
    assert not output.exists()
