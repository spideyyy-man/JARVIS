"""The research tool: search, read pages, answer once, list only the pages really opened."""
import httpx

from conftest import run
from jarvis.llm.offline import match_rules
from jarvis.tools import tab
from jarvis.tools.registry import ToolContext
from jarvis.tools.research import passages

SEARCH = '<div class="result"><a class="result__a" href="https://example.com/a">Tower</a><a class="result__snippet">tall</a></div>'
PAGE = "<html><body><main><p>Welcome to our website, please read the cookie notice first.</p><p>The Eiffel tower is 330 metres tall, including its antennas.</p></main></body></html>"


def test_passages_pick_what_answers_the_question():
    text = "A long line about cookies and newsletters and accounts.\n" * 30 + "The Eiffel tower is 330 metres tall, with antennas."
    assert "330 metres" in passages(text, "how tall is the Eiffel tower", 200)


def test_research_answers_from_opened_pages_and_drops_made_up_links(jarvis, monkeypatch):
    asked = []

    async def model(app, prompt):
        asked.append(prompt)
        return "It is 330 m [1]. More at https://evil.example/x"

    monkeypatch.setattr(tab, "ask_model", model)
    jarvis.http_transport = httpx.MockTransport(lambda r: httpx.Response(200, text=SEARCH if "duckduckgo" in r.url.host else PAGE, headers={"content-type": "text/html"}))
    ctx = ToolContext(jarvis, agent="research", actor="chat", task_id=None, conversation_id=None)
    got = run(jarvis.executor.call("research", {"question": "how tall is the Eiffel tower"}, ctx)).data
    assert "330 metres" in asked[0] and got["answer"] == "It is 330 m [1]. More at"
    assert got["sources"] == [{"title": "Tower", "url": "https://example.com/a", "opened": True}]


def test_find_out_goes_to_research_and_file_search_is_unchanged():
    assert match_rules("find out who won the 2024 cricket world cup", {})[1][0] == "research"
    assert match_rules("check the internet for train timings to Madurai", {})[1] == ("research", {"question": "train timings to Madurai"})
    assert match_rules("find my file report", {})[1][0] == "search_files"
