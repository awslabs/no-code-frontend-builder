# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read global agents from the same home directory used by Kiro CLI."""

import errno
import json
import os
import re
import stat
import subprocess
from pathlib import Path

from config import logger
from platform_utils import USE_WSL
from validation import validate_unlinked_project_path

_AGENT_NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')


class AgentConfigError(ValueError):
    """A selected agent cannot be loaded without losing its configuration."""


def global_agent_directory() -> Path:
    """Resolve Linux HOME through WSL only when an agent read is requested."""
    if not USE_WSL:
        return Path.home() / '.kiro' / 'agents'

    try:
        # wslpath exposes the Linux directory as a Windows-accessible path.
        # This fixed command contains no agent names or other user input.
        result = subprocess.run(
            ['wsl.exe', 'bash', '-lc', 'wslpath -w "$HOME/.kiro/agents"'],
            shell=False, capture_output=True, text=True, timeout=15,
            encoding='utf-8',
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise AgentConfigError('Cannot locate global Kiro agents in WSL') from exc
    path = result.stdout.strip()
    if result.returncode != 0 or not path or len(path.splitlines()) != 1:
        raise AgentConfigError('Cannot locate global Kiro agents in WSL')
    return Path(path)


def read_global_agents() -> dict[str, dict]:
    """Return readable object configs, keyed consistently by their agent name."""
    directory = global_agent_directory()
    agents: dict[str, dict] = {}
    try:
        configs = sorted(directory.glob('*.json'))
        for config in configs:
            try:
                data = json.loads(config.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError, UnicodeError) as exc:
                logger.debug('Cannot read global Kiro agent %s: %s', config, exc)
                continue
            if not isinstance(data, dict):
                continue
            name = data.get('name') or config.stem
            if not isinstance(name, str) or not _AGENT_NAME_RE.fullmatch(name):
                continue
            agents.setdefault(name, data)
    except OSError as exc:
        raise AgentConfigError('Cannot read the global Kiro agents directory') from exc
    return agents


def load_global_agent(name: str) -> dict:
    """Fail closed if a selected config is missing, invalid, or unreadable."""
    if not isinstance(name, str) or not _AGENT_NAME_RE.fullmatch(name):
        raise AgentConfigError('Invalid Kiro agent name')
    agents = read_global_agents()
    if name not in agents:
        raise AgentConfigError(
            f"Cannot read selected Kiro agent '{name}'; check its global agent config"
        )
    return agents[name]


# mcp.json locations kiro-cli loads for a ``useLegacyMcpJson`` / ``includeMcpJson``
# agent: the global and legacy files under the user's home, and the workspace
# equivalents under the project. Relative to each root.
_MCP_JSON_RELATIVE = (
    ('.kiro', 'settings', 'mcp.json'),
    ('.aws', 'amazonq', 'mcp.json'),
)


class UnsafeWorkspaceMcpConfig(OSError):
    """A project's own mcp.json is reached through a link or is not a regular file."""


def workspace_mcp_json_files(project_path: Path) -> list[Path]:
    """The project's own mcp.json files, refusing any that are unsafe to load.

    These files come with the project (an imported repository can ship them),
    unlike the user's own files under their home. Each candidate is checked
    before anything reads it: a link at any level below the project root, or
    a candidate that is not a regular file (a FIFO would block the read),
    raises ``UnsafeWorkspaceMcpConfig``. kiro-cli loads the same files itself
    for a legacy-MCP agent, so the caller refuses the run instead of skipping
    the file. Missing candidates are left out.
    """
    project = Path(project_path)
    found: list[Path] = []
    for parts in _MCP_JSON_RELATIVE:
        path = project.joinpath(*parts)
        if not validate_unlinked_project_path(path, project):
            raise UnsafeWorkspaceMcpConfig(
                errno.ELOOP, 'Refusing a project MCP config reached through a link', str(path))
        try:
            mode = os.lstat(path).st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        if not stat.S_ISREG(mode):
            raise UnsafeWorkspaceMcpConfig(
                errno.EINVAL, 'Refusing a project MCP config that is not a regular file', str(path))
        found.append(path)
    return found


def _mcp_server_names(path: Path) -> set[str]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return set()
    servers = data.get('mcpServers') if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return set()
    return {key for key in servers if isinstance(key, str) and key}


def read_mcp_server_names(project_path: Path) -> set[str]:
    """Server names from the mcp.json files kiro-cli loads for a legacy-MCP agent.

    Covers the user's home (``~/.kiro/settings/mcp.json`` and the legacy
    ``~/.aws/amazonq/mcp.json``), resolved through WSL on Windows, and the
    workspace equivalents under ``project_path``. The user's own files are
    best-effort: a missing, unreadable, or malformed file is skipped, and a WSL
    home-resolution failure still returns the workspace names. A workspace
    file is checked first (``workspace_mcp_json_files``), and an unsafe one
    raises ``UnsafeWorkspaceMcpConfig`` before any file is read. The caller
    trusts these servers by name under the experimental "all tools" preset; a
    name missed here only means that server's tools are refused, never that
    anything extra is trusted.
    """
    workspace = workspace_mcp_json_files(project_path)
    candidates: list[Path] = []
    try:
        # global_agent_directory() is <home>/.kiro/agents (WSL-aware), so its
        # grandparent is the home that roots the mcp.json files.
        home = global_agent_directory().parent.parent
        candidates += [home.joinpath(*parts) for parts in _MCP_JSON_RELATIVE]
    except AgentConfigError as exc:
        logger.debug('read_mcp_server_names: cannot resolve the Kiro home: %s', exc)

    names: set[str] = set()
    for path in [*candidates, *workspace]:
        names |= _mcp_server_names(path)
    return names
