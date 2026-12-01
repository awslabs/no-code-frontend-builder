# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Per-project Kiro agent: the project's model and a trust boundary at its root.

kiro-cli reads project-local agents from ``<cwd>/.kiro/agents/``, so before
each run the app renders ``<project>/.kiro/agents/ncfb-<project>.json`` from
the project's settings and passes ``--agent ncfb-<project>``. Settings stay
the source of truth; the file is a rendering of them and is rewritten every
run. It lives in the project (never in the user's global ``~/.kiro/agents``),
is kept between runs so Kiro IDE sees the same agent when the project is
opened there, and is excluded from versions, exports, diffs and the code view.

The agent carries two things:

* The selected model. kiro-cli 2.21+ ignores ``--model`` in
  ``--no-interactive`` mode; the ``model`` field of an agent config is the
  one channel honoured before the message is processed.
* Tool trust scoped to the project directory. kiro-cli 2.x honours
  ``toolsSettings.<tool>.allowedPaths`` as the auto-approval boundary for
  the file tools (read, write, glob, grep), and in non-interactive mode a
  path outside it is refused outright because there is nobody to ask.
  Scoping those paths to the project's absolute root keeps the file tools
  inside the project on 2.x; on 3.x that was not re-verified (see
  SECURITY.md). Shell stays pre-approved, and is not confined, because npm,
  vite and tsc are how a frontend gets built.

Three things widen that boundary and are therefore stripped from a base agent
and never generated as blanket entries: a ``trustAllTools`` field, a blanket
``allowedTools`` list (``["*"]`` or even ``["write"]`` pre-approves the tool
for every path), and the ``--trust-all-tools`` flag, which kiro-cli applies
over the agent's own settings. The caller (``settings_service.kiro_chat_args``)
drops the flag whenever a project agent is in use. ``--trust-tools=<names>``
does *not* override the paths.

Nor does ``--trust-tools`` take away what the agent pre-approves: under
``--trust-tools=read,glob,grep`` the regular rendering's ``allowedCommands``
still let shell commands run. Read-only runs (Ask mode, the design review and
import analysis) therefore get their own rendering,
``ncfb-<project>-readonly.json``, whose ``tools`` list holds only read, glob
and grep, so the model has no write or shell tool to call. kiro-cli applies
an agent's tool list on ``--resume`` too, so an Ask that continues the edit
conversation is still read-only. A separate file also means a read-only run
never rewrites the agent an edit running at the same time is using.

The optional "all tools" preset re-adds an ``allowedTools`` list, but a narrow
one: an ``@<server>`` entry for each MCP server the agent loads, plus the web
tools. Those entries pre-approve only MCP and network tools, never the built-in
file tools, so the project scope still holds (a bare ``*`` or ``@*/*`` would
also match the file tools and void it). The default preset emits no
``allowedTools`` and drops the base agent's MCP servers, and its mcp.json
loading, entirely; so does the read-only rendering. Under all tools, the
project's own mcp.json files must be ordinary files reached without a link,
or the agent is not prepared and the run is refused.

If the user chose one of their own agents, the rendering starts from a copy
of that agent's config so its prompt, resources, hooks and (under all tools)
MCP servers still apply; only the identity, model and trust layer are
replaced. With no agent chosen the base is the user's kiro-cli default agent,
or, when that is a built-in with no config file, a synthesized default. kiro-cli
reads a missing ``tools`` list as *no* tools, and a model with no tools narrates
fake tool calls instead of editing files, so the synthesized default gets the
``*`` wildcard; a user agent keeps whatever list it had.

A base agent's own ``deniedCommands`` (shell) and ``deniedPaths`` (file tools)
are preserved and merged with a built-in block list (``rm`` outside the
project, ``sudo``, ``git push``, ``npm publish``); deny rules only tighten.

The V2 renderings neither copy nor write ``permissions.rules``. First
generation on V3 uses a separate files-only profile, built from scratch by
``ensure_v3_generation_agent``. It does not translate or inherit a base agent.
"""

import json
import os
import re
import stat
from pathlib import Path

from config import logger
from global_agent_config import (
    AgentConfigError, global_agent_directory, load_global_agent, read_mcp_server_names,
    workspace_mcp_json_files,
)
from platform_utils import USE_WSL, windows_to_wsl_path
from safe_write import ensure_unlinked_dir, write_text_atomic
from validation import require_unlinked_project_path

PRODUCT_ID = 'no-code-frontend-builder'
AGENT_PREFIX = 'ncfb-'
AGENT_DIR = Path('.kiro') / 'agents'
_SLUG_RE = re.compile(r'[^a-z0-9._-]+')

# Built-in tools that take a path and honour toolsSettings.*.allowedPaths.
PATH_SCOPED_TOOLS = ('read', 'write', 'glob', 'grep')
# The only tools a read-only rendering offers, and the suffix of its name.
# Must equal settings_service.READ_ONLY_TOOLS (asserted in the unit tests);
# a local literal for the same import-cycle reason as _ALL_TOOLS_PRESET.
READ_ONLY_TOOLS = ('read', 'glob', 'grep')
READ_ONLY_SUFFIX = '-readonly'
# Fields copied from a base agent that would widen trust past the project
# scope, so they are always dropped before the scoped settings are applied:
#   - trustAllTools / allowedTools pre-approve tools regardless of path;
#   - permissions is the IDE 1.0 / CLI V3 capability block, ignored by kiro-cli
#     2.x but honoured by a V3 engine, where a copied fs_write allow rule would
#     let writes escape the project. The V2 renderer writes its own allowedTools
#     (under the all_tools preset) after this strip.
_BLANKET_TRUST_FIELDS = ('trustAllTools', 'allowedTools', 'permissions')

# Must equal settings_service.TOOL_TRUST_ALL (asserted in the unit tests).
# Kept as a local literal so project_agent does not import settings_service:
# project_files imports project_agent, and settings_service imports
# project_files, so the reverse edge would be a cycle.
_ALL_TOOLS_PRESET = 'all_tools'
# Built-in network tools pre-approved by name under the all_tools preset.
_WEB_TOOLS = ('web_search', 'web_fetch')
# Agent fields that make kiro-cli load the mcp.json files under the user's
# home and the project (``useLegacyMcpJson``, and its newer name
# ``includeMcpJson``). Only the all_tools rendering keeps them.
_MCP_JSON_FIELDS = ('useLegacyMcpJson', 'includeMcpJson')

# Shell commands denied under every preset. kiro-cli matches each as a regex
# with deny-before-allow (verified on 2.31.0: a deny applies even when the
# shell tool is trust-listed). Wrapped in .* at both ends so a match is found
# whether kiro anchors or searches the command text. The rm pattern deliberately
# has no .* between ``rm`` and its target, so a command separator (&&, ;, |)
# after an in-project ``rm -rf dist`` cannot be swallowed into the match; it
# fires only when rm's own target begins with /, ~, $HOME or ... This is a
# backstop against accidents and obvious instructions ("rm -rf ~"), not a
# security boundary: it does not stop shutil.rmtree or an MCP server.
_DENIED_COMMANDS = (
    r'.*\bsudo\b.*',
    r'.*\bgit\s+push\b.*',
    r'.*\bnpm\s+publish\b.*',
    r'.*\brm\s+(?:-\S+\s+)*[\'"]?(?:/|~|\$HOME|\.\.).*',
)


def _str_list(value) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def agent_name_for(project_path: Path, *, read_only: bool = False) -> str:
    """``ncfb-<project>`` with the folder name reduced to a safe agent name.

    The read-only rendering is ``ncfb-<project>-readonly``.
    """
    slug = _SLUG_RE.sub('-', project_path.name.lower()).strip('-.')
    return AGENT_PREFIX + (slug or 'project') + (READ_ONLY_SUFFIX if read_only else '')


def agent_file_for(project_path: Path, *, read_only: bool = False) -> Path:
    return project_path / AGENT_DIR / f'{agent_name_for(project_path, read_only=read_only)}.json'


def is_generated_agent_file(rel_path: Path) -> bool:
    """True for ``.kiro/agents/ncfb-*.json`` relative to a project root."""
    # Case-insensitive for the same reason as project_files.should_exclude:
    # on APFS/NTFS `.KIRO/Agents/NCFB-x.json` is the generated agent file.
    parts = tuple(part.rstrip(' .').casefold() for part in rel_path.parts)
    return (len(parts) == 3 and parts[0] == '.kiro' and parts[1] == 'agents'
            and parts[2].startswith(AGENT_PREFIX.casefold()) and parts[2].endswith('.json'))


def project_scope_glob(project_path: Path) -> str:
    """The ``allowedPaths`` pattern covering everything under the project.

    Absolute, so the scope does not depend on the working directory kiro-cli
    happens to run in. On Windows kiro-cli runs inside WSL and sees the
    project through ``/mnt/<drive>/...``, so the pattern is written in that
    form; ``build_kiro_command`` converts the cwd the same way.
    """
    root = str(project_path.resolve())
    if USE_WSL:
        root = windows_to_wsl_path(root)
    return root.replace('\\', '/').rstrip('/') + '/**'


def project_tools_settings(project_path: Path, base: dict | None = None) -> dict:
    """``toolsSettings`` confining the path tools to the project.

    Keeps a base agent's settings for other tools (MCP tool options,
    ``subagent`` lists) but replaces every path-scoped tool's entry and the
    shell entry, so a base agent's ``allowedPaths: ["**"]`` cannot survive
    into the rendering. A base agent's own ``deniedPaths`` (per file tool) and
    ``deniedCommands`` (shell) are carried through, merged with the app's block
    list: deny rules only ever tighten, so keeping the user's is safe.
    """
    base = base or {}
    scope = project_scope_glob(project_path)
    settings = {k: v for k, v in base.items()
                if isinstance(k, str) and k not in PATH_SCOPED_TOOLS and k != 'shell'}
    for tool in PATH_SCOPED_TOOLS:
        entry: dict = {'allowedPaths': [scope]}
        base_entry = base.get(tool)
        denied = _str_list(base_entry.get('deniedPaths')) if isinstance(base_entry, dict) else []
        if denied:
            entry['deniedPaths'] = denied
        settings[tool] = entry
    # Shell cannot be confined to a directory by pattern; a frontend build
    # needs npm, vite and tsc, so commands are pre-approved. The block list and
    # any deny rules from the base agent still apply (deny beats allow).
    base_shell = base.get('shell')
    if not isinstance(base_shell, dict):
        base_shell = {}
    denied_commands = list(dict.fromkeys([*_DENIED_COMMANDS, *_str_list(base_shell.get('deniedCommands'))]))
    settings['shell'] = {'allowedCommands': ['.*'], 'deniedCommands': denied_commands}
    return settings


def _resolve_base_agent(base_name: str, default_agent_name: str | None) -> dict:
    """The agent config to render from.

    An explicitly selected agent fails closed (AgentConfigError) if it cannot
    be read, rather than silently losing its configuration. With no selection,
    fall back to the user's kiro-cli default agent, so a build behaves as it
    did before project agents existed, when kiro-cli used that agent. If the
    default is unset or names a built-in with no config file (``kiro_default``),
    emulate what the built-in default loads: all tools plus the user's mcp.json
    servers (``useLegacyMcpJson``), which the all_tools preset then trusts by
    name.
    """
    if base_name:
        return dict(load_global_agent(base_name))
    if default_agent_name:
        try:
            return dict(load_global_agent(default_agent_name))
        except AgentConfigError:
            logger.info('project_agent: kiro-cli default agent %r has no readable '
                        'config; using the built-in default rendering', default_agent_name)
    return {'tools': ['*'], 'useLegacyMcpJson': True}


def _all_tools_allowed(agent: dict, project_path: Path) -> list[str]:
    """``allowedTools`` for the experimental preset: every MCP server the agent
    loads, by exact name, plus the web tools.

    An ``@server`` entry pre-approves only that server's tools, so the built-in
    file tools stay governed by their ``allowedPaths`` (unlike ``*`` or
    ``@*/*``, which also match built-ins and would void the project scope). A
    server whose name is ``builtin`` or contains a glob metacharacter is
    skipped for the same reason.
    """
    names: set[str] = set()
    servers = agent.get('mcpServers')
    if isinstance(servers, dict):
        names.update(k for k in servers if isinstance(k, str) and k)
    if agent.get('useLegacyMcpJson'):
        names |= read_mcp_server_names(project_path)
    elif agent.get('includeMcpJson'):
        # kiro-cli loads the project's own mcp.json for this field too. Its
        # servers are not trusted by name here (that is unchanged), but an
        # unsafe file is refused before kiro-cli can load it.
        workspace_mcp_json_files(project_path)
    allowed = ['@' + n for n in sorted(names)
               if n != 'builtin' and '*' not in n and '?' not in n]
    allowed.extend(_WEB_TOOLS)
    return allowed


def render_project_agent(project_path: Path, settings: dict | None,
                         *, default_agent_name: str | None = None,
                         read_only: bool = False) -> dict:
    """The agent config for ``project_path`` under these settings.

    ``default_agent_name`` is the user's kiro-cli default agent, resolved by
    the caller (``kiro_cli``) and used only when the settings pick no agent.
    ``read_only`` renders the variant whose only tools are read, glob and
    grep, whatever the tool-trust preset.
    """
    settings = settings or {}
    model = (settings.get('model') or '').strip()
    base_name = (settings.get('agent') or '').strip()
    agent = _resolve_base_agent(base_name, default_agent_name)
    for field in _BLANKET_TRUST_FIELDS:
        agent.pop(field, None)
    agent['name'] = agent_name_for(project_path, read_only=read_only)
    if model:
        agent['model'] = model
    else:
        # No selection: kiro-cli's own default model applies, not whatever
        # the base agent pinned (the app's model picker is the one control).
        agent.pop('model', None)
    agent['toolsSettings'] = project_tools_settings(project_path, agent.get('toolsSettings'))
    if read_only:
        # The model gets no write or shell tool at all: a tool that is not in
        # the list cannot be called, whatever toolsSettings pre-approves.
        agent['tools'] = list(READ_ONLY_TOOLS)
        agent['toolsSettings'] = {t: agent['toolsSettings'][t] for t in READ_ONLY_TOOLS}
        agent.pop('mcpServers', None)
        for field in _MCP_JSON_FIELDS:
            agent.pop(field, None)
    elif (settings.get('tool_trust') or '').strip() == _ALL_TOOLS_PRESET:
        # Experimental: keep the base agent's MCP servers (and legacy mcp.json
        # loading) and pre-approve them, plus the web tools, by name.
        agent['allowedTools'] = _all_tools_allowed(agent, project_path)
    else:
        # Files and shell only (the default): no MCP, no web. Drop the
        # servers so a build does not start processes it cannot use.
        agent.pop('mcpServers', None)
        for field in _MCP_JSON_FIELDS:
            agent.pop(field, None)
    agent['description'] = (
        f"Generated by {PRODUCT_ID} from this project's settings"
        + (f" (based on the '{base_name}' agent)" if base_name else '')
        + ('. Read-only: its only tools are read, glob and grep. ' if read_only else '. ')
        + 'Its settings scope the file tools to this project directory; on Kiro CLI 3.x '
        + 'that limit may not hold. '
        + 'Rewritten before every run; change the model, agent or tool trust in the app instead.'
    )
    return agent


def ensure_project_agent(project_path: Path, settings: dict | None,
                         *, default_agent_name: str | None = None,
                         read_only: bool = False) -> str | None:
    """Render the project's agent file for these settings.

    Returns the agent name to pass with ``--agent``. An unreadable selected
    agent raises AgentConfigError rather than replacing its configuration
    with defaults. Returns ``None`` when the file cannot be prepared safely,
    and the caller then refuses to start the run: without the project agent,
    kiro-cli would use the user's own agent and the command-line trust flag,
    with no project path limit.

    The project root may be a link (a linked import), but ``.kiro``,
    ``.kiro/agents`` and the agent file must not be: a repository can ship
    any of them as a link to a host file, so each is checked before it is
    created, read or replaced. The root itself is never created, so a run
    cannot bring a deleted project folder back. Under the all_tools preset
    the project's own mcp.json files are checked the same way, during
    rendering and before they are read; kiro-cli would load an unsafe one
    itself, so it also means ``None``.
    """
    target = agent_file_for(project_path, read_only=read_only)
    try:
        agent = render_project_agent(project_path, settings, default_agent_name=default_agent_name,
                                     read_only=read_only)
        _write_agent_if_changed(project_path, target, agent)
    except OSError as exc:
        logger.warning('project_agent: could not prepare %s: %s', target, exc)
        return None
    return str(agent['name'])


def _write_agent_if_changed(project_path: Path, target: Path, agent: dict) -> None:
    rendered = json.dumps(agent, indent=2, ensure_ascii=False) + '\n'
    ensure_unlinked_dir(target.parent, project_path)
    require_unlinked_project_path(target, project_path)
    # Never open a FIFO or device for comparison; the atomic writer refuses it.
    if not target.is_file() or target.read_text(encoding='utf-8') != rendered:
        write_text_atomic(target, rendered, root=project_path)


def _has_standalone_hooks(directory: Path) -> bool:
    # V3 discovers standalone hooks independently of the profile's inline hooks.
    # Refuse an indeterminate or linked hooks directory without reading its files.
    if directory.is_symlink() or (hasattr(directory, 'is_junction') and directory.is_junction()):
        return True
    try:
        return next(directory.iterdir(), None) is not None
    except FileNotFoundError:
        return False


def _unrestricted_file_profile(profile: dict) -> bool:
    # Only recognize fields whose meaning we can preserve by offering fewer
    # tools. Never infer intent from a prompt, policy, or an unknown field.
    empty_fields: dict[str, tuple[object, ...]] = {
        'prompt': ('',), 'model': ('',), 'resources': ([],), 'hooks': ({}, []),
        'excludedTools': ([],), 'mcpServers': ({},), 'permissions': ({}, {'rules': []}),
    }
    flags = {'includeMcpJson', 'useLegacyMcpJson', 'includePowers'}
    if (profile.get('tools') != ['*'] or not isinstance(profile.get('description', ''), str)
            or profile.keys() - ({'name', 'description', 'tools', 'toolsSettings'} | empty_fields.keys() | flags)
            or any(profile[k] not in empty_fields[k] for k in empty_fields if k in profile)
            or any(profile[k] is not False for k in flags if k in profile)):
        return False
    # V3 denies *all* shell calls. Recognized shell-only command rules are
    # therefore preserved by a stronger deny; file-tool settings are not.
    tool_settings = profile.get('toolsSettings', {})
    if not isinstance(tool_settings, dict) or tool_settings.keys() - {'shell'}:
        return False
    shell = tool_settings.get('shell', {})
    return (isinstance(shell, dict) and not (shell.keys() - {'allowedCommands', 'deniedCommands'})
            and all(isinstance(v, list) and all(isinstance(s, str) for s in v) for v in shell.values()))


def _unique_json_fields(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate profile field')
    return result


def v3_default_agent_compatible(name: str) -> bool:
    """Can V3 replace this implicit global default without dropping a restriction?

    An empty string means the CLI verified that no default is configured.
    Failures return False, without logging personal configuration. This check
    performs no CLI/model lookup on the supported native platform and never writes.
    """
    if USE_WSL or not isinstance(name, str) or (name and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', name)):
        return False
    try:
        directory = global_agent_directory()
        kiro_home = os.environ.get('KIRO_HOME')
        if kiro_home and Path(kiro_home).resolve() != directory.parent.resolve():
            return False
        require_unlinked_project_path(directory.parent / 'hooks', directory.parent.parent)
        if _has_standalone_hooks(directory.parent / 'hooks'):
            return False
        if not name:
            return True
        if os.environ.get('KIRO_AGENT_CONFIG_DIR'):
            return False  # The normal global lookup cannot attest an alternate directory.

        # Global profiles can declare a name different from their filename.
        # Read each candidate once; unlike the V2 loader, an unreadable or
        # ambiguous identity cannot be skipped or resolved by directory order.
        require_unlinked_project_path(directory, directory.parent.parent)
        selected = None
        for path in directory.iterdir():
            suffix = path.suffix.casefold()
            if suffix == '.md':
                return False
            if suffix != '.json':
                continue
            if path.suffix != '.json' or not stat.S_ISREG(path.lstat().st_mode):
                return False
            data = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_unique_json_fields)
            if not isinstance(data, dict):
                return False
            identity = data.get('name', path.stem)
            if not isinstance(identity, str) or not identity:
                return False
            if identity.casefold() == name.casefold() or path.stem.casefold() == name.casefold():
                if selected is not None or identity != name or path.stem != name:
                    return False
                selected = data
        return selected is not None and _unrestricted_file_profile(selected)
    except (OSError, ValueError, RuntimeError):
        return False


def ensure_v3_generation_agent(project_path: Path, settings: dict | None, *,
                               default_agent_name: str | None = None) -> str | None:
    """Prepare the files-only agent for a fresh V3 build with this workspace as cwd.

    The caller selects the engine and supplies validated settings. An implicit
    global default is checked, never copied; an explicitly selected agent
    must not be substituted, even if it looks unrestricted.
    """
    settings = settings or {}
    if (settings.get('agent') not in (None, '')
            or settings.get('tool_trust', 'files_and_shell') != 'files_and_shell'):
        return None
    model = settings.get('model')
    if model not in (None, '') and (not isinstance(model, str)
                                    or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', model)):
        return None
    if not v3_default_agent_compatible('' if default_agent_name is None else default_agent_name):
        return None

    name = agent_name_for(project_path) + '-v3-generated'
    target = project_path / AGENT_DIR / f'{name}.json'
    # Use V3's workspace anchor, not an unanchored glob or a path interpolated
    # into one. The complementary deny still applies if another scope allows.
    rules: list[dict] = []
    for capability in ('fs_read', 'fs_write'):
        rules.append({'capability': capability, 'effect': 'deny', 'exclude': ['./**']})
        rules.append({'capability': capability, 'effect': 'allow', 'match': ['./**']})
    rules.append({'capability': 'fs_write', 'effect': 'deny', 'match': ['./.kiro/**']})
    for capability in ('shell', 'mcp', 'web_fetch', 'web_search', 'subagent',
                       'skill', 'power', 'context', 'diagnostics', 'sandbox_network'):
        rules.append({'capability': capability, 'effect': 'deny'})
    agent = {
        'name': name,
        'description': 'Edit workspace files for the initial application build.',
        'tools': ['read_file', 'list_directory', 'fs_write', 'str_replace'],
        'permissions': {'rules': rules},
        'includeMcpJson': False,
        'includePowers': False,
    }
    if model:
        agent['model'] = model
    try:
        global_dir = global_agent_directory()
        kiro_home = os.environ.get('KIRO_HOME')
        if kiro_home and Path(kiro_home).resolve() != global_dir.parent.resolve():
            return None  # Cannot establish which global hooks directory V3 will load.
        config_dir = os.environ.get('KIRO_AGENT_CONFIG_DIR')
        if config_dir and (not Path(config_dir).is_absolute() or Path(config_dir).resolve() != target.parent.resolve()):
            return None  # A directory override can skip workspace agent discovery.
        local_hooks = require_unlinked_project_path(project_path / '.kiro' / 'hooks', project_path)
        if (global_dir.resolve().is_relative_to(project_path.resolve())
                or _has_standalone_hooks(global_dir.parent / 'hooks') or _has_standalone_hooks(local_hooks)):
            return None
        _write_agent_if_changed(project_path, target, agent)
    except (AgentConfigError, OSError, RuntimeError, UnicodeError) as exc:
        logger.warning('project_agent: could not prepare the V3 generation agent: %s', exc)
        return None
    return name
