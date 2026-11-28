# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Discovery SSE contract with synthetic kiro-cli stdout."""

import json

import kiro_integration


def _reply(client, message, conversation=()):
    response = client.post('/api/backwards/stream', json={'input': message, 'conversation': conversation})
    assert response.status_code == 200
    assert response.mimetype == 'text/event-stream'
    events = [json.loads(line.removeprefix('data: ')) for line in response.get_data(as_text=True).splitlines() if line]
    assert events[-1] == {'done': True}
    return ''.join(event['text'] for event in events[:-1])


def test_discovery_returns_lists_under_their_spec_sections(client, monkeypatch):
    question = 'Which changes should a volunteer be able to make?'
    prompts = []
    spec = (
        '# Repair queue\n'
        '## Core Features\n'
        '- Show open repairs.\n'
        '  Display Completed in 30 seconds beneath it.\n'
        '  Show a \N{CHECK MARK} when done.\n'
        '  - Group by workbench.\n'
        '+ Mark a repair ready.\n'
        '* Use a \N{CHECK MARK} label for ready repairs.\n'
        '\n'
        '## Out of Scope\n'
        '- No remote sync.\n'
        '## Success Metrics\n'
        '- Find a ready repair in under 30 seconds.\n'
        '- Show "Completed in" next to the elapsed time.\n'
        '- 4: the target number of repairs per shift.\n'
        '1. Verify the time on a shared tablet.\n'
    )
    turns = iter([[f'> {question}'], spec.splitlines()])

    def fake_cli(prompt, *args, **kwargs):
        prompts.append(prompt)
        return next(turns)

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_cli)
    idea = 'Help me define a repair queue.'
    first = _reply(client, idea)
    assert first == question + '\n'
    history = [{'role': 'user', 'content': idea}, {'role': 'assistant', 'content': first}]
    assert _reply(client, 'Write the specification.', history) == spec
    assert f'assistant: {first}' in prompts[1]


def test_discovery_filters_tool_output_and_diff_but_keeps_adjacent_bullets(client, monkeypatch):
    lines = [
        'Welcome to Kiro CLI',
        '> ## Core Features',
        '\x1b[2m[tool] Reading src/Queue.tsx:1\x1b[0m',
        '[warn] failed to set model',
        '[denied] tool permission approval is not supported in non-interactive mode.',
        '[tool] Editing src/Queue.tsx',
        '-    4: const label = oldLabel;',
        '+    4: const label = newLabel;',
        'Updating the label (using tool: write)',
        'diff --git a/queue.txt b/queue.txt',
        'index 123abc0..765def0 100644',
        '--- a/queue.txt',
        '+++ b/queue.txt',
        '@@ -3,2 +3,2 @@',
        ' unchanged context',
        '- previous label',
        '+ replacement label',
        '- Keep the ready count visible.',
        '- Completed in 0.042s',
        'Completed in 0.042s',
        '+const unused = true;',
        '-const unused = false;',
        '[tool] status: Completed',
        'Time: 0.15s',
        'Which status comes next?',
    ]
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', lambda *a, **kw: iter(lines))
    assert _reply(client, 'Review the queue features.') == (
        '## Core Features\n- Keep the ready count visible.\nWhich status comes next?\n'
    )
