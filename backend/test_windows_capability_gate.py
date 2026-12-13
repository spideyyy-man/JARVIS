"""Native Windows CI gate: verify capability launch stays disabled without a sandbox."""
import sys
from pathlib import Path

import pytest

from jarvis.capability_runtime import IsolationUnavailable, build_sandbox_command


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows CI only")
def test_windows_capability_runtime_fails_closed(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    with pytest.raises(IsolationUnavailable, match="Linux bubblewrap"):
        build_sandbox_command(package, "demo.server")
