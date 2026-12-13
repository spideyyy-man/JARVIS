"""Native Windows regression gate: the Linux bubblewrap builder must not be used on Windows."""
import sys
from pathlib import Path

import pytest

from jarvis.capability_runtime import IsolationUnavailable, build_sandbox_command


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows CI only")
def test_linux_bubblewrap_builder_is_not_a_windows_fallback(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    with pytest.raises(IsolationUnavailable, match="Linux bubblewrap"):
        build_sandbox_command(package, "demo.server")
