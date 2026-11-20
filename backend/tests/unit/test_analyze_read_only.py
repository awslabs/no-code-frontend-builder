# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""POST /api/projects/analyze must run the agent read-only.

The analysed directory is an arbitrary host path (often a third-party repo)
whose files the agent is told to read, so prompt injection there must not
reach write or shell tools. Critique and Ask already pass read_only=True.
"""
import json
from unittest.mock import patch

import project_service


def test_analyze_runs_kiro_read_only(tmp_path):
    (tmp_path / 'package.json').write_text('{"name": "x"}')
    seen = {}

    def fake_run(prompt, cwd, app_state=None, timeout=60, settings=None, read_only=False):
        seen['read_only'] = read_only
        seen['cwd'] = cwd
        return {'type': 'vite', 'dev_command': 'npm run dev', 'port_arg': 'cli:--port'}

    with patch.object(project_service, 'run_kiro_for_json', side_effect=fake_run), \
         patch.object(project_service, 'load_prompt', return_value='prompt'):
        events = list(project_service.analyze_project({'path': str(tmp_path)}, app_state=None)())

    assert seen['read_only'] is True
    assert seen['cwd'] == str(tmp_path.resolve())
    assert events, 'analysis produced no events'
    assert 'error' not in json.loads(events[0].split('data: ', 1)[1])
