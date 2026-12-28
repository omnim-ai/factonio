"""Scripted offline replies for diagnose.py. Nothing here is ever sent to a model."""

import json
from types import SimpleNamespace
from unittest.mock import patch

CONVERTED = ("plain", "oauth")


def inspect(*sources, name="inspect_case"):
    return (name, {"sources": list(sources)})


def field(key, name="report_field"):
    return (name, {"key": key})


BOTH = [inspect("badge", "escort")]
FACTS = [field("active_bay"), field("east_code")]
SINGLES = [[inspect("badge")], [inspect("escort")]]
# Each turn is a final answer, a list of requests, or a provider failure.
SCRIPTS = {
    "decision": {
        "plain": [BOTH, "wait_for_escort"],
        "oauth": [BOTH, "wait_for_escort"],
        "prefix": [[inspect("badge", "escort", name="mcp__inspect_case")], "wait_for_escort"],
        "partial": [[inspect("badge")], "wait_for_escort"],
        "wrong_final": [*SINGLES, "admit_now"],
        "bad_request": [*SINGLES, [("inspect_case", "{")]],
        "last_read": [*SINGLES, BOTH],
        "recovery": [[inspect("badge", name="open_archive"), inspect("lobby")], BOTH, "wait_for_escort"],
        "gap": [BOTH, TimeoutError("scripted provider failure")],
    },
    "lookup": {
        "plain": [FACTS, "M952"],
        "oauth": [FACTS, "M952"],
        "prefix": [[field("east_code", name="mcp__report_field")], "M952"],
        "partial": [[("read_file", {"path": "report.json"})], "M952"],
    },
}


def direct(turn, model):
    """The response shape live.respond reads. A string argument stays raw, so scripts can send broken JSON."""
    calls = [] if isinstance(turn, str) else turn
    message = SimpleNamespace(
        content=turn if isinstance(turn, str) else None,
        tool_calls=[
            SimpleNamespace(
                id=str(i), function=SimpleNamespace(name=n, arguments=a if isinstance(a, str) else json.dumps(a))
            )
            for i, (n, a) in enumerate(calls)
        ],
    )
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=2, total_tokens=12)
    return SimpleNamespace(model=model, usage=usage, choices=[SimpleNamespace(message=message)])


def convert(turn, model, messages, tools, oauth):
    """Send one turn through Hermes' real Anthropic auxiliary client. Only the network client is replaced."""
    from agent.auxiliary_client import AnthropicAuxiliaryClient
    from tools.registry import registry

    allowed = []

    def create(**request):
        blocks = [SimpleNamespace(type="text", text=turn)] if isinstance(turn, str) else []
        for i, (name, arguments) in enumerate([] if isinstance(turn, str) else turn):
            if registry.get_schema(name):
                raise ValueError("the control tool must be unknown to Hermes")
            # Echo the name exactly as Hermes offered it on the wire.
            (wire,) = {t["name"] for t in request["tools"]} & {name, "mcp__" + name}
            allowed.append({name, wire})
            blocks.append(SimpleNamespace(type="tool_use", id=str(i), name=wire, input=arguments))
        return SimpleNamespace(
            content=blocks,
            stop_reason="end_turn" if isinstance(turn, str) else "tool_use",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    native = SimpleNamespace(messages=SimpleNamespace(create=create))
    client = AnthropicAuxiliaryClient(native, model, "", "https://api.anthropic.com", is_oauth=oauth)
    response = client.chat.completions.create(model=model, messages=messages, tools=tools, max_tokens=512)
    names = [call.function.name for call in response.choices[0].message.tool_calls or []]
    if len(names) != len(allowed) or any(n not in ok for n, ok in zip(names, allowed, strict=True)):
        raise ValueError("Hermes returned a name that was neither offered nor sent")
    return response


class Replay:
    """Replace call_llm for one attempt, so the lane's own route and usage checks still run."""

    def __init__(self, case, turns):
        self.case = case
        self.turns = list(turns)
        self.finished = False
        self.patch = patch("agent.auxiliary_client.call_llm", self)

    def __enter__(self):
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()

    def __call__(self, *, provider, model, messages, tools, route_info, **_):
        self.finished = False
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            self.finished = not self.turns
            raise turn
        route_info["provider"] = provider
        if self.case in CONVERTED:
            response = convert(turn, model, messages, tools, self.case == "oauth")
        else:
            response = direct(turn, model)
        self.finished = not self.turns
        return response
