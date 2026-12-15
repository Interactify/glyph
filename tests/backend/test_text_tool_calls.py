"""A model that writes its tool calls as TEXT must still be understood. When it isn't, the call is
treated as the final answer and the run ends after ONE turn having done nothing.

That happened for real: a Charter Studio session emitted

    <tool_call><function=atlas_read><parameter=area></parameter></function></tool_call>
    <tool_call><function=files><parameter=action>list</parameter>…

which the JSON-only promoter didn't recognise, so the interview never started and no charter was
written. The session just read "done"."""
import json

from glyph.agent.loop import extract_text_tool_calls


class _Reg:
    def __init__(self, names):
        self._names = set(names)

    def get(self, name):
        return object() if name in self._names else None


_REG = _Reg({"atlas_read", "files", "browser", "search"})


# --- the XML dialect (the one that broke the charter run) ------------------------------------------

def test_promotes_the_qwen_hermes_xml_form():
    raw = ("<tool_call>\n<function=atlas_read>\n<parameter=area>\nsrc/ui\n</parameter>\n"
           "</function>\n</tool_call>")
    calls = extract_text_tool_calls(raw, _REG)
    assert len(calls) == 1
    assert calls[0].name == "atlas_read"
    assert json.loads(calls[0].arguments) == {"area": "src/ui"}


def test_promotes_every_call_in_the_turn_not_just_the_first():
    """The real transcript had TWO calls; dropping the second silently loses work."""
    raw = ("<tool_call>\n<function=atlas_read>\n<parameter=area>\n\n</parameter>\n</function>\n</tool_call>\n"
           "<tool_call>\n<function=files>\n<parameter=action>\nlist\n</parameter>\n"
           "<parameter=path>\n.\n</parameter>\n</function>\n</tool_call>")
    calls = extract_text_tool_calls(raw, _REG)
    assert [c.name for c in calls] == ["atlas_read", "files"]
    assert json.loads(calls[1].arguments) == {"action": "list", "path": "."}


def test_xml_form_works_without_the_tool_call_wrapper():
    calls = extract_text_tool_calls("<function=search>\n<parameter=q>pricing</parameter>\n</function>", _REG)
    assert len(calls) == 1 and json.loads(calls[0].arguments) == {"q": "pricing"}


def test_empty_parameter_becomes_an_empty_string_not_a_dropped_key():
    calls = extract_text_tool_calls(
        "<function=atlas_read>\n<parameter=area>\n\n</parameter>\n</function>", _REG)
    assert json.loads(calls[0].arguments) == {"area": ""}


def test_unknown_tools_are_not_promoted():
    assert extract_text_tool_calls("<function=rm_rf><parameter=path>/</parameter></function>", _REG) == []


# --- tag-per-tool XML dialect (<use_files><action>list</action>…</use_files>) ----------------------

def test_promotes_use_tool_xml_form_from_qwen4_session():
    raw = (
        "Jeg kan hjælpe med at lave en prompt til et Super Mario 3D-spil. Lad mig undersøge:\n\n"
        "<use_files>\n<action>list</action>\n<path>.</path>\n</use_files>"
    )
    calls = extract_text_tool_calls(raw, _REG)
    assert len(calls) == 1
    assert calls[0].name == "files"
    assert json.loads(calls[0].arguments) == {"action": "list", "path": "."}


def test_promotes_bare_tool_xml_form_when_body_is_only_param_tags():
    raw = "<files>\n<action>write</action>\n<path>a.html</path>\n<content><h1>Hi</h1></content>\n</files>"
    calls = extract_text_tool_calls(raw, _REG)
    assert len(calls) == 1
    assert calls[0].name == "files"
    assert json.loads(calls[0].arguments) == {"action": "write", "path": "a.html", "content": "<h1>Hi</h1>"}


def test_does_not_promote_prose_unknown_or_truncated_tag_tool_calls():
    assert extract_text_tool_calls("<files>just talking about files</files>", _REG) == []
    assert extract_text_tool_calls("<use_rm_rf><path>/</path></use_rm_rf>", _REG) == []
    assert extract_text_tool_calls("<use_files>\n<action>list</action>", _REG) == []


# --- the JSON dialect still works ------------------------------------------------------------------

def test_still_promotes_a_fenced_json_call():
    calls = extract_text_tool_calls('```json\n{"tool": "files", "arguments": {"action": "list"}}\n```', _REG)
    assert len(calls) == 1 and calls[0].name == "files"


def test_promotes_hermes_json_inside_tool_call_tags():
    calls = extract_text_tool_calls('<tool_call>\n{"name": "search", "arguments": {"q": "x"}}\n</tool_call>',
                                    _REG)
    assert len(calls) == 1 and calls[0].name == "search"


def test_prose_is_not_a_tool_call():
    assert extract_text_tool_calls("I'll look at the atlas next. It has {some braces} in it.", _REG) == []
    assert extract_text_tool_calls("", _REG) == []


def test_promoted_calls_get_unique_ids():
    raw = ("<function=atlas_read><parameter=area>a</parameter></function>"
           "<function=files><parameter=action>list</parameter></function>")
    calls = extract_text_tool_calls(raw, _REG)
    assert len({c.id for c in calls}) == 2


# --- repairing arguments a local model got slightly wrong ------------------------------------------

from glyph.agent.loop import repair_json_args


def test_repairs_the_real_charter_failure():
    """Verbatim from a charter run: the wrapper marker bled into the arguments AND the object was
    closed with `]]` instead of `]}`, so the clarify question was refused mid-interview."""
    raw = ('{"question": "Spørgsmål 4 af 5: Hvilke konkurrenter?", '
           '"options": ["Landsbyen", "Webhuset", "N/A - vi har fået etableret os"]]\n'
           '[END_TOOL_REQUEST]\n')
    fixed = json.loads(repair_json_args(raw))
    assert fixed["question"].startswith("Spørgsmål 4 af 5")
    assert fixed["options"][-1] == "N/A - vi har fået etableret os"


def test_strips_wrapper_markers():
    assert json.loads(repair_json_args('[TOOL_REQUEST]{"a": 1}[END_TOOL_REQUEST]')) == {"a": 1}
    assert json.loads(repair_json_args('```json\n{"a": 1}\n```')) == {"a": 1}
    assert json.loads(repair_json_args('<tool_call>{"a": 1}</tool_call>')) == {"a": 1}


def test_closes_what_was_left_open():
    assert json.loads(repair_json_args('{"a": [1, 2')) == {"a": [1, 2]}
    assert json.loads(repair_json_args('{"a": {"b": 1}')) == {"a": {"b": 1}}


def test_brackets_inside_strings_are_never_touched():
    fixed = json.loads(repair_json_args('{"q": "an array looks like [1, 2] and an object like {x}"}'))
    assert fixed["q"] == "an array looks like [1, 2] and an object like {x}"


def test_escaped_quotes_inside_strings_survive():
    fixed = json.loads(repair_json_args('{"q": "he said \\"hi\\" to me"}'))
    assert fixed["q"] == 'he said "hi" to me'


def test_valid_json_is_returned_unchanged_in_meaning():
    assert json.loads(repair_json_args('{"a": 1, "b": [2, 3]}')) == {"a": 1, "b": [2, 3]}


# --- garbage must never become a real call ---------------------------------------------------------
# Seen in the wild: a malformed emission was promoted into a `clarify` whose QUESTION was the literal
# string "<parameter=query>". Because clarify waits for a human with no timeout, the run then blocked
# forever behind a prompt nobody could answer, re-shown on every refresh.

def test_a_nested_or_truncated_emission_is_not_promoted():
    reg = _Reg({"clarify", "search"})
    raw = "<function=clarify>\n<parameter=question>\n<parameter=query>\n</function>"
    for c in extract_text_tool_calls(raw, reg):
        assert "<parameter" not in c.arguments, f"promoted junk: {c.arguments}"


def test_a_truncated_emission_promotes_nothing():
    """The real signature: the model was cut off mid-call, so parameters are never closed."""
    reg = _Reg({"search", "clarify"})
    assert extract_text_tool_calls("<function=search>\n<parameter=query>dub", reg) == []


def test_an_argument_holding_call_syntax_is_rejected():
    reg = _Reg({"search"})
    raw = ("<function=search>\n<parameter=query>\n&lt;function=browser&gt;\n</parameter>\n</function>"
           .replace("&lt;", "<").replace("&gt;", ">").replace("<function=browser>", "<tool_call>x</tool_call>"))
    assert extract_text_tool_calls(raw, reg) == []


def test_clean_xml_calls_are_still_promoted():
    """The guard must not throw out well-formed calls."""
    reg = _Reg({"search"})
    calls = extract_text_tool_calls("<function=search>\n<parameter=query>dubai</parameter>\n</function>", reg)
    assert len(calls) == 1 and json.loads(calls[0].arguments) == {"query": "dubai"}


async def test_clarify_refuses_a_question_that_is_really_tool_syntax():
    """The second half of the failure: even if something junk reaches it, it must not block."""
    from glyph.builtin.tools import ClarifyTool, ClarifyArgs
    t = ClarifyTool()
    t.asker = lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not ask the user"))
    res = await t.run(ClarifyArgs(question="<parameter=query>"))
    assert res["ok"] is False and "malformed tool call" in res["error"]


async def test_clarify_refuses_an_empty_question():
    from glyph.builtin.tools import ClarifyTool, ClarifyArgs
    t = ClarifyTool()
    t.asker = lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not ask the user"))
    assert (await t.run(ClarifyArgs(question="   ")))["ok"] is False


async def test_a_real_question_still_reaches_the_user():
    from glyph.builtin.tools import ClarifyTool, ClarifyArgs
    t = ClarifyTool()
    asked = {}

    async def asker(q, options, multi):
        asked["q"] = q
        return "Dubai"
    t.asker = asker
    res = await t.run(ClarifyArgs(question="  Which city?  "))
    assert res["ok"] is True and res["answer"] == "Dubai"
    assert asked["q"] == "Which city?"          # trimmed, but asked
