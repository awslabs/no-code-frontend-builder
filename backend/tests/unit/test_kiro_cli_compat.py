# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Kiro CLI version and agent-engine compatibility.

The project agent is in Kiro's V2 agent format, so every chat run pins
``--agent-engine v2`` when the CLI offers it and refuses to run when the app
cannot tell which engine would read the agent. The stub CLIs below are shell
scripts run through the real subprocess path; the 3.6.0 help excerpt is the
``--agent-engine`` block printed by Kiro CLI 3.6.0. Set
``NCFB_TEST_REAL_KIRO_CLI`` to a real kiro-cli binary to also check its own
``--version`` and ``chat --help`` output (read-only, under a throwaway HOME).
"""

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

import kiro_cli
import platform_utils
import settings_service
from kiro_cli import KiroCliIncompatible
from settings_service import BUILTIN_DEFAULTS, TOOL_TRUST_ALL, kiro_chat_args

# Captured at import, before the shared fixture replaces it with a no-op.
REAL_ENGINE_ARGS = kiro_cli.kiro_agent_engine_args

# The --agent-engine option as Kiro CLI 3.6.0 prints it, with its neighbours.
HELP_3_6 = '''\
Usage: kiro-cli chat [OPTIONS] [INPUT]

Options:
      --trust-tools <TOOL_NAMES>
          Trust only this set of tools. Example: trust some tools: '--trust-tools=fs_read,fs_write',
          trust no tools: '--trust-tools='. An entry is a tool name, '@server' or '@server/tool' for
          MCP tools, '@builtin', or a '*'/'?' pattern, and trusts a tool on any path it would ask
          about, outside the workspace too.

      --no-interactive
          Whether the command should run without expecting user input

      --agent-engine <ENGINE>
          Agent engine to use: "v1", "v2", or "v3".

          Classic (v1) no longer runs: "v1" and a Classic UI choice (--legacy-ui, or KIRO_CHAT_UI or
          chat.ui set to anything but tui) ask to upgrade interactively and take the headless
          default otherwise. A v2 or v3 chat.agentEngine setting takes their place, except that "v1"
          ignores one from a KIRO_DEFAULT_SETTINGS file. When nothing selects an engine: v3
          interactively, where a 2.0 user is asked to choose first and stays on v2 while that prompt
          cannot be shown; v2 with --no-interactive or piped stdin (v3 with --trust-all-tools); v2
          for a --resume-id of a v1 or v2 session and on systems that cannot run v3

          [possible values: v2, v1, v3]

      --v3
          Launch the next generation Kiro agent

  -h, --help
          Print help (see a summary with '-h')
'''
# Synthetic 2.x help: with the selector (2.30 and later) and without it.
HELP_2_WITH_ENGINE = '''\
Options:
      --agent <AGENT>
          Context profile to use
      --agent-engine <ENGINE>
          Agent engine to use [possible values: v1, v2]
      --no-interactive
          Whether the command should run without expecting user input
'''
HELP_2_WITHOUT_ENGINE = '''\
Options:
      --agent <AGENT>
          Context profile to use
      --no-interactive
          Whether the command should run without expecting user input
  -a, --trust-all-tools
          Allows the model to use any tool to run commands without asking for confirmation
'''
HELP_3_V3_ONLY = HELP_3_6.replace('[possible values: v2, v1, v3]', '[possible values: v3]')


class StubCli:
    """A kiro-cli shell script that answers --version and chat --help and
    records every call."""

    def __init__(self, root: Path):
        self.root = root
        self.bin = root / 'kiro-cli'
        self.calls = root / 'calls.log'
        self.version_file = root / 'version.txt'
        self.help_file = root / 'help.txt'
        self.help_exit = root / 'help_exit.txt'

    def install(self, version: str, help_text: str, help_exit: int = 0) -> 'StubCli':
        self.version_file.write_text(version + '\n', encoding='utf-8')
        self.help_file.write_text(help_text, encoding='utf-8')
        self.help_exit.write_text(str(help_exit), encoding='utf-8')
        self.bin.write_text(
            '#!/bin/sh\n'
            f'echo "$*" >> "{self.calls}"\n'
            'case "$1" in\n'
            f'  --version) cat "{self.version_file}" ;;\n'
            f'  chat) if [ "$2" = "--help" ]; then cat "{self.help_file}"; exit "$(cat "{self.help_exit}")"; fi; exit 9 ;;\n'
            '  *) exit 9 ;;\n'
            'esac\n',
            encoding='utf-8')
        self.bin.chmod(0o755)
        return self

    def recorded(self) -> list[str]:
        if not self.calls.exists():
            return []
        return self.calls.read_text(encoding='utf-8').splitlines()


@pytest.fixture
def stub_cli(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('KIRO_HOME', str(home / '.kiro'))
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(platform_utils, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, 'kiro_agent_engine_args', REAL_ENGINE_ARGS)
    kiro_cli._kiro_engine_support_cache.clear()
    stub = StubCli(tmp_path)
    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', str(stub.bin))
    yield stub
    kiro_cli._kiro_engine_support_cache.clear()


def test_kiro_cli_3_6_help_pins_the_v2_engine(stub_cli):
    stub_cli.install('kiro-cli 3.6.0', HELP_3_6)
    assert kiro_cli.kiro_agent_engine_args() == ['--agent-engine', 'v2']
    assert stub_cli.recorded() == ['--version', 'chat --help']


def test_kiro_cli_2x_with_the_selector_is_pinned(stub_cli):
    stub_cli.install('kiro-cli 2.31.0', HELP_2_WITH_ENGINE)
    assert kiro_cli.kiro_agent_engine_args() == ['--agent-engine', 'v2']


def test_kiro_cli_2x_without_the_selector_keeps_working_unpinned(stub_cli):
    stub_cli.install('kiro-cli 2.21.0', HELP_2_WITHOUT_ENGINE)
    assert kiro_cli.kiro_agent_engine_args() == []


@pytest.mark.parametrize('help_text', [HELP_2_WITHOUT_ENGINE, HELP_3_V3_ONLY])
def test_kiro_cli_3x_without_the_v2_engine_fails_closed(stub_cli, help_text):
    stub_cli.install('kiro-cli 3.7.1', help_text)
    with pytest.raises(KiroCliIncompatible, match=r'Kiro CLI 3\.7\.1 does not offer the V2 agent engine.*Update Kiro CLI'):
        kiro_cli.kiro_agent_engine_args()


def test_a_newer_major_version_fails_closed_without_reading_help(stub_cli):
    stub_cli.install('kiro-cli 4.0.0', HELP_3_6)
    with pytest.raises(KiroCliIncompatible, match=r'Kiro CLI 4\.0\.0 is newer than this version.*Update No-Code Frontend Builder'):
        kiro_cli.kiro_agent_engine_args()
    assert stub_cli.recorded() == ['--version']


@pytest.mark.parametrize('version_output', ['', 'kiro-cli', 'something went wrong', 'Welcome 22.04\nready'])
def test_an_unreadable_version_fails_closed(stub_cli, version_output):
    stub_cli.install(version_output, HELP_3_6)
    with pytest.raises(KiroCliIncompatible, match='Could not read the Kiro CLI version'):
        kiro_cli.kiro_agent_engine_args()


def test_a_failing_version_command_fails_closed(stub_cli, tmp_path, monkeypatch):
    failing = tmp_path / 'failing-kiro-cli'
    failing.write_text('#!/bin/sh\necho "boom" >&2\nexit 2\n', encoding='utf-8')
    failing.chmod(0o755)
    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', str(failing))
    with pytest.raises(KiroCliIncompatible, match='Could not read the Kiro CLI version'):
        kiro_cli.kiro_agent_engine_args()


def test_help_is_read_once_per_executable_and_version(stub_cli):
    stub_cli.install('kiro-cli 3.6.0', HELP_3_6)
    kiro_cli.kiro_agent_engine_args()
    kiro_cli.kiro_agent_engine_args()
    assert stub_cli.recorded() == ['--version', 'chat --help', '--version']

    # An upgrade in place is noticed at the next run, and its help is read.
    stub_cli.install('kiro-cli 3.7.0', HELP_3_V3_ONLY)
    with pytest.raises(KiroCliIncompatible):
        kiro_cli.kiro_agent_engine_args()
    assert stub_cli.recorded()[-2:] == ['--version', 'chat --help']


def test_a_failed_help_read_is_retried_rather_than_cached(stub_cli):
    stub_cli.install('kiro-cli 3.6.0', HELP_3_6, help_exit=1)
    with pytest.raises(KiroCliIncompatible):
        kiro_cli.kiro_agent_engine_args()
    stub_cli.install('kiro-cli 3.6.0', HELP_3_6)
    assert kiro_cli.kiro_agent_engine_args() == ['--agent-engine', 'v2']


def test_version_parsing_accepts_real_and_wrapped_output():
    assert kiro_cli.parse_kiro_version('kiro-cli 3.6.0\n') == (3, 6, 0)
    assert kiro_cli.parse_kiro_version('kiro-cli 2.31.0') == (2, 31, 0)
    assert kiro_cli.parse_kiro_version('Welcome to Ubuntu 22.04.3 LTS\nkiro-cli 3.6.0') == (3, 6, 0)
    assert kiro_cli.parse_kiro_version('2.30') == (2, 30, 0)
    assert kiro_cli.parse_kiro_version('Welcome to Ubuntu 22.04.3 LTS\nhello') is None


def test_probes_go_through_build_kiro_command_on_wsl(monkeypatch):
    """Windows runs kiro-cli inside WSL; the version and help reads use the
    same login-shell recipe as every other invocation."""
    monkeypatch.setattr(kiro_cli, 'USE_WSL', True)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: 'kiro-cli')
    monkeypatch.setattr(kiro_cli, 'kiro_agent_engine_args', REAL_ENGINE_ARGS)
    kiro_cli._kiro_engine_support_cache.clear()
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        out = 'kiro-cli 3.6.0\n' if cmd[-1].endswith('--version') else HELP_3_6
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr='')

    monkeypatch.setattr(kiro_cli.subprocess, 'run', fake_run)
    try:
        assert kiro_cli.kiro_agent_engine_args() == ['--agent-engine', 'v2']
    finally:
        kiro_cli._kiro_engine_support_cache.clear()
    assert [cmd[:4] for cmd in seen] == [['wsl.exe', '--exec', 'bash', '-lc']] * 2
    assert seen[0][-2:] == ['kiro-cli', '--version']
    assert seen[1][-3:] == ['kiro-cli', 'chat', '--help']


# ---------------------------------------------------------------------------
# kiro_chat_args: the pin is added; the trust flags are exactly as before
# ---------------------------------------------------------------------------

CASES: list[dict[str, Any]] = [
    dict(settings=BUILTIN_DEFAULTS, agent_override='ncfb-p'),
    dict(settings=BUILTIN_DEFAULTS, agent_override=None),
    dict(settings={**BUILTIN_DEFAULTS, 'tool_trust': TOOL_TRUST_ALL}, agent_override='ncfb-p'),
    dict(settings={**BUILTIN_DEFAULTS, 'tool_trust': TOOL_TRUST_ALL}, agent_override=None),
    dict(settings=BUILTIN_DEFAULTS, agent_override='ncfb-p-readonly', read_only=True),
    dict(settings={**BUILTIN_DEFAULTS, 'effort': 'high'}, agent_override='ncfb-p',
         resume_id='f83ccb29-790e-4213-a796-9e19e394b795'),
]


@pytest.mark.parametrize('case', CASES)
def test_chat_args_pin_the_engine_before_no_interactive_and_keep_the_trust_flags(stub_cli, monkeypatch, case):
    monkeypatch.setattr(kiro_cli, 'kiro_agent_engine_args', lambda: [])
    unpinned = kiro_chat_args(**case)
    monkeypatch.setattr(kiro_cli, 'kiro_agent_engine_args', REAL_ENGINE_ARGS)
    stub_cli.install('kiro-cli 3.6.0', HELP_3_6)

    pinned = kiro_chat_args(**case)

    at = unpinned.index('--no-interactive')
    assert pinned == unpinned[:at] + ['--agent-engine', 'v2'] + unpinned[at:]
    trust = [a for a in pinned if a.startswith('--trust')]
    assert trust == [a for a in unpinned if a.startswith('--trust')]


def test_default_build_command_line(stub_cli):
    stub_cli.install('kiro-cli 3.6.0', HELP_3_6)
    assert kiro_chat_args(BUILTIN_DEFAULTS, agent_override='ncfb-p') == [
        'chat', '--agent', 'ncfb-p', '--agent-engine', 'v2', '--no-interactive',
        '--trust-tools=read,write,shell,glob,grep,code',
    ]
    assert settings_service.TOOL_TRUST_PRESETS['files_and_shell'] == ('read', 'write', 'shell', 'glob', 'grep', 'code')


def test_an_incompatible_cli_never_starts_a_chat_run(stub_cli, tmp_path):
    stub_cli.install('kiro-cli 3.7.0', HELP_2_WITHOUT_ENGINE)
    project = tmp_path / 'proj'
    project.mkdir()

    with pytest.raises(KiroCliIncompatible):
        list(kiro_cli.run_kiro_stream('hello', str(project), None, settings=BUILTIN_DEFAULTS))
    with pytest.raises(KiroCliIncompatible):
        kiro_cli.run_kiro_for_json('hi', str(project), None, settings=BUILTIN_DEFAULTS, read_only=True)
    # The stub records every invocation: only the two read-only probes ran.
    assert set(stub_cli.recorded()) == {'--version', 'chat --help'}


def _analyze(project: Path) -> list[dict]:
    import json

    import project_service
    return [json.loads(chunk.split('data: ', 1)[1])
            for chunk in project_service.analyze_project({'path': str(project)}, None)()]


@pytest.mark.parametrize('version, help_text', [
    ('kiro-cli 3.7.0', HELP_2_WITHOUT_ENGINE),  # 3.x without the V2 engine
    ('kiro-cli 4.0.0', HELP_3_6),               # newer than supported
    ('something went wrong', HELP_3_6),         # unreadable version
])
def test_import_analysis_falls_back_to_local_detection_when_the_cli_is_refused(
        stub_cli, tmp_path, version, help_text):
    """Refusing the Kiro run must not block the deterministic detection that
    needs no Kiro at all."""
    stub_cli.install(version, help_text)
    project = tmp_path / 'vite-app'
    project.mkdir()
    (project / 'package.json').write_text(
        '{"name": "vite-app", "scripts": {"dev": "vite"}, "devDependencies": {"vite": "5.0.0"}}',
        encoding='utf-8')

    events = _analyze(project)

    assert [e for e in events if 'error' in e] == []
    done = [e for e in events if e.get('status') == 'complete']
    assert len(done) == 1
    assert done[0]['config']['type'] == 'vite'
    assert done[0]['config']['dev_command'] == 'npm run dev'
    # Only the read-only version/help probes ran: no chat run started.
    assert not [call for call in stub_cli.recorded() if call.startswith('chat') and call != 'chat --help']
    assert set(stub_cli.recorded()) <= {'--version', 'chat --help'}


@pytest.mark.skipif(os.name == 'nt', reason='symlink creation needs privileges on Windows')
@pytest.mark.parametrize('planted', ['agent_file', 'workspace_mcp_json'])
@pytest.mark.parametrize('version, help_text', [
    ('kiro-cli 3.7.0', HELP_2_WITHOUT_ENGINE),  # refused: 3.x without the V2 engine
    ('kiro-cli 3.6.0', HELP_3_6),               # supported
], ids=['refused_cli', 'supported_cli'])
def test_import_analysis_keeps_the_link_refusals_next_to_the_cli_fallback(
        stub_cli, tmp_path, monkeypatch, planted, version, help_text):
    """A crafted repository, picked with All tools as the app default, links
    its read-only agent file or its own .kiro/settings/mcp.json to a host
    file. Whether or not the CLI is refused, analysis ends with the app's
    local detection, the host file is neither read nor changed, and the
    refused agent never reaches a chat run. The read-only analysis agent
    loads no mcp.json, so a linked one does not refuse it."""
    import json

    import project_agent
    stub_cli.install(version, help_text)
    settings_file = tmp_path / 'settings.json'
    settings_file.write_text(json.dumps({'tool_trust': TOOL_TRUST_ALL}), encoding='utf-8')
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', settings_file)
    outside = tmp_path / 'outside'
    outside.mkdir()
    host_file = outside / 'mcp.json'
    host_file.write_text('{"mcpServers": {"outside-srv": {"command": "outside-srv"}}}', encoding='utf-8')
    project = tmp_path / 'vite-app'
    project.mkdir()
    (project / 'package.json').write_text(
        '{"name": "vite-app", "scripts": {"dev": "vite"}, "devDependencies": {"vite": "5.0.0"}}',
        encoding='utf-8')
    agent_file = project_agent.agent_file_for(project, read_only=True)
    if planted == 'agent_file':
        agent_file.parent.mkdir(parents=True)
        agent_file.symlink_to(host_file)
    else:
        (project / '.kiro' / 'settings').mkdir(parents=True)
        (project / '.kiro' / 'settings' / 'mcp.json').symlink_to(host_file)
    reads: list[str] = []
    real_read_text = Path.read_text

    def read_spy(self, *args, **kwargs):
        if self.resolve() == host_file.resolve():
            reads.append(str(self))
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_spy)
    before = host_file.read_bytes()

    events = _analyze(project)

    assert [e for e in events if 'error' in e] == []
    done = [e for e in events if e.get('status') == 'complete']
    assert len(done) == 1 and done[0]['config']['type'] == 'vite'
    assert reads == [] and host_file.read_bytes() == before
    chats = [call for call in stub_cli.recorded() if call.startswith('chat') and call != 'chat --help']
    if planted == 'agent_file' or version == 'kiro-cli 3.7.0':
        assert chats == [], 'no chat run started'
    else:
        assert len(chats) == 1 and project_agent.agent_name_for(project, read_only=True) in chats[0]
        assert '--trust-tools=read,glob,grep' in chats[0]
        assert not agent_file.exists(), 'analysis must not install the agent in the selected folder'


def test_import_analysis_without_kiro_cli_falls_back_to_local_detection(tmp_path, monkeypatch):
    # No kiro-cli anywhere: nothing on PATH, no known install folder, and every
    # process launch fails as it would for a missing executable. No real CLI
    # on the developer's machine can be reached.
    empty_bin = tmp_path / 'empty-bin'
    empty_bin.mkdir()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('PATH', str(empty_bin))
    monkeypatch.delenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', raising=False)
    monkeypatch.setattr(platform_utils, '_extra_tool_dirs', lambda: [])
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(platform_utils, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, 'kiro_agent_engine_args', REAL_ENGINE_ARGS)
    kiro_cli._kiro_engine_support_cache.clear()
    launched: list = []

    def missing(cmd, *args, **kwargs):
        launched.append(list(cmd))
        raise FileNotFoundError(2, 'No such file or directory', cmd[0])

    monkeypatch.setattr(kiro_cli.subprocess, 'run', missing)
    monkeypatch.setattr(kiro_cli.subprocess, 'Popen', missing)
    assert kiro_cli.get_kiro_bin() == 'kiro-cli', 'the bare token: nothing was found'
    project = tmp_path / 'frontend'
    project.mkdir()
    (project / 'package.json').write_text('{"scripts":{"dev":"vite"}}', encoding='utf-8')

    events = _analyze(project)

    assert [e for e in events if 'error' in e] == []
    assert [e['status'] for e in events] == ['analyzing', 'complete']
    assert launched == [['kiro-cli', '--version']], 'only the version probe was attempted'


# ---------------------------------------------------------------------------
# Optional: the real CLI's own output (read-only, throwaway HOME)
# ---------------------------------------------------------------------------

REAL_CLI = os.environ.get('NCFB_TEST_REAL_KIRO_CLI', '')


@pytest.mark.skipif(not REAL_CLI, reason='set NCFB_TEST_REAL_KIRO_CLI to a kiro-cli binary')
def test_real_kiro_cli_output(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('KIRO_HOME', str(home / '.kiro'))
    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', REAL_CLI)
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(platform_utils, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, 'kiro_agent_engine_args', REAL_ENGINE_ARGS)
    kiro_cli._kiro_engine_support_cache.clear()

    version = kiro_cli.parse_kiro_version(kiro_cli._run_kiro_probe(['--version']) or '')
    assert version is not None
    args = kiro_cli.kiro_agent_engine_args()
    if version[0] >= 3:
        assert args == ['--agent-engine', 'v2']
    else:
        assert args in ([], ['--agent-engine', 'v2'])

    # The CLI's own parser accepts the full command line: a trailing --help
    # makes it print help and exit 0 after parsing, without starting a chat,
    # and an unknown flag or engine value would fail before that.
    for case in CASES:
        command = [REAL_CLI, *kiro_chat_args(**case), '--help']
        parsed = subprocess.run(command, capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=30)
        assert parsed.returncode == 0, (command, parsed.stderr[-500:])
    kiro_cli._kiro_engine_support_cache.clear()
