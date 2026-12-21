from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest

from jarvis.tools.browser import BrowserSession


@pytest.mark.skipif(os.environ.get("JARVIS_BROWSER_SMOKE") != "1", reason="runs in the dedicated Linux Chromium CI job")
def test_persistent_browser_session_with_real_chromium(tmp_path, monkeypatch):
    pytest.importorskip("playwright.async_api")
    monkeypatch.setenv("JARVIS_BROWSER_HEADLESS", "1")
    monkeypatch.setenv("JARVIS_BROWSER_CHANNEL", "chromium")
    monkeypatch.setenv("JARVIS_BROWSER_NO_SANDBOX", "1")

    app = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path))
    browser = BrowserSession(app)

    async def scenario():
        try:
            first = await browser.ensure()
            await first.set_content("<html><title>JARVIS first tab</title><body>first</body></html>")
            first_id = browser.active_tab_id

            second = await browser.ensure(new_tab=True)
            await second.set_content("<html><title>JARVIS second tab</title><body>second</body></html>")
            second_id = browser.active_tab_id

            assert first_id and second_id and first_id != second_id
            assert len(browser.tabs()) == 2
            assert await second.title() == "JARVIS second tab"

            selected = await browser.ensure(first_id)
            await selected.bring_to_front()
            assert browser.active_tab_id == first_id
            assert await selected.title() == "JARVIS first tab"

            await browser.close_tab(second_id)
            assert [tab["tab_id"] for tab in browser.tabs()] == [first_id]
        finally:
            await browser.close()

    asyncio.run(scenario())
