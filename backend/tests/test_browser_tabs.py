import asyncio
from types import SimpleNamespace

import pytest

from jarvis.security import Level, SecurityError
from jarvis.tools.browser import BrowserSession, register as register_browser
from jarvis.tools.registry import ToolContext, ToolRegistry


class FakePage:
    def __init__(self, url="about:blank"):
        self.url = url
        self.closed = False
        self.brought_to_front = False

    async def bring_to_front(self):
        self.brought_to_front = True

    async def evaluate(self, _script):
        return {"title": "fake page"}

    def is_closed(self):
        return self.closed

    async def close(self):
        self.closed = True


class FakeContext:
    def __init__(self, pages=None):
        self.pages = list(pages or [])

    async def new_page(self):
        page = FakePage()
        self.pages.append(page)
        return page


class FakeApp:
    pass


def make_session():
    session = BrowserSession(FakeApp())
    first = FakePage("https://example.com")
    second = FakePage("https://openai.com")
    session._ctx = FakeContext([first, second])
    return session, first, second


def test_tabs_are_given_stable_ids_and_active_tab_is_reported():
    session, first, second = make_session()

    async def scenario():
        selected = await session.ensure()
        assert selected is second
        tabs = session.tabs()
        assert [tab["tab_id"] for tab in tabs] == ["tab-1", "tab-2"]
        assert [tab["active"] for tab in tabs] == [False, True]
        assert await session.ensure("tab-1") is first
        assert session.active_tab_id == "tab-1"
        assert session.tabs()[0]["active"] is True

    asyncio.run(scenario())


def test_opening_new_tab_preserves_existing_tabs():
    session, first, second = make_session()

    async def scenario():
        new_page = await session.ensure(new_tab=True)
        tabs = session.tabs()
        assert new_page not in (first, second)
        assert len(tabs) == 3
        assert tabs[-1]["active"] is True
        assert session.active_tab_id == "tab-3"
        assert await session.ensure("tab-2") is second

    asyncio.run(scenario())


def test_unknown_tab_is_rejected():
    session, _, _ = make_session()

    async def scenario():
        with pytest.raises(SecurityError, match="Unknown or closed browser tab"):
            await session.ensure("tab-999")

    asyncio.run(scenario())


def test_closed_tab_is_removed_and_another_tab_becomes_active():
    session, first, second = make_session()

    async def scenario():
        await session.ensure("tab-2")
        await session.close_tab("tab-2")
        tabs = session.tabs()
        assert [tab["tab_id"] for tab in tabs] == ["tab-1"]
        assert tabs[0]["active"] is True
        assert session.page is first

    asyncio.run(scenario())


def test_closing_last_tab_creates_a_replacement():
    session, first, second = make_session()
    session._ctx.pages = [first]

    async def scenario():
        await session.ensure("tab-1")
        await session.close_tab("tab-1")
        assert len(session.tabs()) == 1
        assert session.page is not first
        assert session.tabs()[0]["active"] is True

    asyncio.run(scenario())



def test_browser_close_is_capability_gated_and_requires_approval():
    class CapabilityApp:
        def __init__(self):
            self.enabled = True

        def capabilities(self):
            return {"browser_control": self.enabled}

    app = CapabilityApp()
    registry = ToolRegistry()
    register_browser(registry, app)
    tool = registry.get("browser_close")

    assert tool.level is Level.CONFIRM
    assert tool.preview({"tab_id": "tab-1"}) == "Close browser tab tab-1"
    assert tool.preview({}) == "Close the entire Spideyy browser session"

    app.enabled = False
    with pytest.raises(SecurityError, match="browser control"):
        tool.preview({"tab_id": "tab-1"})
    with pytest.raises(SecurityError, match="browser control"):
        asyncio.run(tool.handler(ToolContext(app), tab_id="tab-1"))



def test_switch_tab_brings_selected_page_to_foreground(tmp_path):
    class SwitchApp:
        def __init__(self):
            self.enabled = True
            self.browser = None
            self.settings = SimpleNamespace(data_dir=tmp_path, host="127.0.0.1", port=0)

        def capabilities(self):
            return {"browser_control": self.enabled}

    app = SwitchApp()
    session, first, _ = make_session()
    session.app = app
    app.browser = session
    registry = ToolRegistry()
    register_browser(registry, app)
    tool = registry.get("browser_switch_tab")

    async def scenario():
        await tool.handler(ToolContext(app), tab_id="tab-1")
        assert first.brought_to_front is True
        assert session.active_tab_id == "tab-1"

    asyncio.run(scenario())
