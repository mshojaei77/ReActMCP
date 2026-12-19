"""Chat session, context assembly and runtime adapter tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from reactmcp.personal import AgentTurnRunner, ChatService, PersonalStore
from reactmcp.personal.sessions import render_context


class FakeRunner:
    def __init__(self, reply: str | None = None, *, fail: bool = False) -> None:
        self.calls: list[tuple[str, list[dict], str]] = []
        self._reply = reply
        self._fail = fail

    async def run(self, goal: str, history: list[dict], context: str) -> str:
        self.calls.append((goal, history, context))
        if self._fail:
            raise RuntimeError("model unavailable")
        return self._reply or f"reply:{goal}"


async def test_turn_persists_history_and_memory_context(tmp_path: Path) -> None:
    store = PersonalStore(tmp_path / "chat.db")
    runner = FakeRunner()
    service = ChatService(store, runner, history_limit=5, memory_limit=5)
    conversation_id = service.new_conversation("Ada")

    store.add_memory("preference", "Ada prefers concise answers")

    first = await service.send(conversation_id, "Hi, I'm Ada")
    assert first.reply == "reply:Hi, I'm Ada"
    assert first.memory_ids == ()
    assert [message["role"] for message in service.history(conversation_id)] == [
        "user",
        "assistant",
    ]

    second = await service.send(conversation_id, "Ada")
    assert second.reply == "reply:Ada"
    assert second.memory_ids  # FTS should surface the stored preference
    goal, history, context = runner.calls[-1]
    assert goal == "Ada"
    assert [message["role"] for message in history] == ["user", "assistant"]
    assert history[-1]["content"] == "reply:Hi, I'm Ada"
    assert "Ada prefers concise answers" in context
    assert "Hi, I'm Ada" in context

    provenance = store.list_messages(conversation_id)[-1]["provenance"]
    assert provenance["kind"] == "assistant_reply"
    assert set(second.memory_ids) <= set(provenance["memory_ids"])
    store.close()


async def test_context_is_bounded_and_marked(tmp_path: Path) -> None:
    store = PersonalStore(tmp_path / "chat.db")
    runner = FakeRunner(reply="ok")
    service = ChatService(
        store,
        runner,
        history_limit=2,
        max_context_chars=300,
        memory_limit=5,
    )
    conversation_id = service.new_conversation()
    store.add_memory("fact", "short question " + "x" * 2000)

    result = await service.send(conversation_id, "short question")

    assert result.context_truncated is True
    assert result.context_chars <= 300
    assert "truncated" in runner.calls[-1][2]
    store.close()


def test_render_context_never_exceeds_limit() -> None:
    history = [{"role": "user", "content": "u" * 1000}]
    memories = [{"kind": "fact", "content": "m" * 1000}]
    rendered, truncated = render_context(history, memories, max_chars=200)
    assert truncated is True
    assert len(rendered) <= 200
    assert "truncated" in rendered


async def test_runner_failure_leaves_no_assistant_message(tmp_path: Path) -> None:
    store = PersonalStore(tmp_path / "chat.db")
    service = ChatService(store, FakeRunner(fail=True))
    conversation_id = service.new_conversation()

    with pytest.raises(RuntimeError, match="model unavailable"):
        await service.send(conversation_id, "hello")

    messages = store.list_messages(conversation_id)
    assert [message["role"] for message in messages] == ["user"]
    assert messages[0]["content"] == "hello"
    store.close()


async def test_empty_input_is_rejected_without_writes(tmp_path: Path) -> None:
    store = PersonalStore(tmp_path / "chat.db")
    service = ChatService(store, FakeRunner())
    conversation_id = service.new_conversation()

    with pytest.raises(ValueError, match="must not be empty"):
        await service.send(conversation_id, "   ")

    assert store.list_messages(conversation_id) == []
    store.close()


async def test_conversation_delete_removes_messages(tmp_path: Path) -> None:
    store = PersonalStore(tmp_path / "chat.db")
    service = ChatService(store, FakeRunner())
    first = service.new_conversation("One")
    second = service.new_conversation("Two")
    await service.send(first, "hello")

    assert service.conversations(limit=10)[0]["id"] in {first, second}
    assert store.delete_conversation(first) is True
    assert store.list_messages(first) == []
    assert store.get_conversation(second) is not None
    store.close()


async def test_agent_runner_composes_context_into_prompt() -> None:
    class FakeRuntime:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def run(self, prompt: str, **kwargs: object) -> SimpleNamespace:
            self.prompts.append(prompt)
            return SimpleNamespace(answer="done", status="ok")

    runtime = FakeRuntime()
    runner = AgentTurnRunner()
    runner._runtime = runtime  # injected; no model/network in this test

    reply = await runner.run(
        "what next?",
        [{"role": "user", "content": "previous"}],
        "Conversation so far:\nuser: previous",
    )

    assert reply == "done"
    assert runtime.prompts == ["Conversation so far:\nuser: previous\n\nUser: what next?"]


async def test_agent_runner_raises_on_empty_answer() -> None:
    class EmptyRuntime:
        async def run(self, prompt: str, **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(answer="", status="needs_review")

    runner = AgentTurnRunner()
    runner._runtime = EmptyRuntime()

    with pytest.raises(RuntimeError, match="no answer"):
        await runner.run("hi", [], "ctx")
