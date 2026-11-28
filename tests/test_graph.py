from prompt_doctor.graph import extract_graph_prompts

# Hand-written fixture: a small agent-graph JSON where a node carries an
# inline instanceConfiguration.prompt (a plain Mustache string). systemPrompt
# is absent on this node.
SAMPLE_GRAPH = {
    "graphId": "11111111-1111-1111-1111-111111111111",
    "name": "research-assistant",
    "nodes": [
        {
            "id": "22222222-2222-2222-2222-222222222222",
            "name": "Gather sources",
            "agent": {"runtimeId": "claude", "agentId": "claude"},
            "instanceConfiguration": {
                "model": "sonnet",
                "tools": ["WebSearch"],
                "prompt": (
                    "You are the source-gathering step of the research pipeline. "
                    "Find background on: {{topic}} (depth={{depth}})."
                ),
                "initSteps": [{"command": "echo", "args": ["{{topic}}"]}],
            },
        }
    ],
    "edges": [],
}


def test_extracts_plain_string_prompt_with_json_path():
    out = extract_graph_prompts(SAMPLE_GRAPH)
    assert len(out) == 1
    assert out[0]["json_path"] == "nodes[0].instanceConfiguration.prompt"
    assert out[0]["text"].startswith("You are the source-gathering")


def test_skips_object_valued_prompt_and_system_prompt():
    graph = {
        "nodes": [
            {
                "instanceConfiguration": {
                    "prompt": {"preset": "default"},
                    "systemPrompt": {"ref": "shared-prompt", "version": 3},
                }
            }
        ]
    }
    assert extract_graph_prompts(graph) == []


def test_extracts_both_prompt_and_system_prompt_when_both_are_strings():
    graph = {
        "nodes": [
            {"instanceConfiguration": {"prompt": "user prompt text", "systemPrompt": "system text"}}
        ]
    }
    out = extract_graph_prompts(graph)
    paths = {item["json_path"] for item in out}
    assert paths == {
        "nodes[0].instanceConfiguration.prompt",
        "nodes[0].instanceConfiguration.systemPrompt",
    }


def test_multiple_nodes_get_distinct_indices():
    graph = {
        "nodes": [
            {"instanceConfiguration": {"prompt": "first"}},
            {"instanceConfiguration": {"prompt": "second"}},
        ]
    }
    out = extract_graph_prompts(graph)
    assert [item["json_path"] for item in out] == [
        "nodes[0].instanceConfiguration.prompt",
        "nodes[1].instanceConfiguration.prompt",
    ]


def test_non_graph_shapes_return_empty():
    assert extract_graph_prompts({"a": 1}) == []
    assert extract_graph_prompts({"nodes": "not-a-list"}) == []
    assert extract_graph_prompts([1, 2, 3]) == []
    assert extract_graph_prompts(None) == []


def test_blank_prompt_string_is_not_extracted():
    graph = {"nodes": [{"instanceConfiguration": {"prompt": "   "}}]}
    assert extract_graph_prompts(graph) == []


def test_node_without_instance_configuration_is_skipped():
    graph = {"nodes": [{"id": "n0"}, {"instanceConfiguration": {"prompt": "ok"}}]}
    out = extract_graph_prompts(graph)
    assert len(out) == 1
    assert out[0]["json_path"] == "nodes[1].instanceConfiguration.prompt"
