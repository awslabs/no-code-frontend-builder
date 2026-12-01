# Security Policy

## Reporting a Vulnerability

If you suspect a vulnerability in No-Code Frontend Builder, report it privately
to AWS Security through the [AWS Vulnerability Disclosure Program on HackerOne](https://hackerone.com/aws_vdp)
or by emailing [aws-security@amazon.com](mailto:aws-security@amazon.com).
See [AWS vulnerability reporting](https://aws.amazon.com/security/vulnerability-reporting/)
for details. Do not open a public GitHub issue or pull request to disclose it.

Include the affected version or commit, operating system, what you observed,
and the potential impact. Use a minimal example with synthetic data. Leave
out credentials, customer data, and private project files or logs.

For ordinary bugs or feature requests, use
[GitHub Issues](https://github.com/awslabs/no-code-frontend-builder/issues).

## What Runs on Your Computer

Builds and previews are not sandboxed. With the default tool setting, Kiro
runs shell commands without asking, with your user account's access, and those
commands are not limited to the project folder. npm, the preview's
development server and the project's own scripts also run with your account's
access. The app gives Kiro a project agent whose settings keep Kiro's file
tools inside the project folder, but on Kiro CLI 3.x that limit may not hold,
because the default tool setting passes `--trust-tools` (see Kiro CLI
Compatibility below). None of this is an operating-system sandbox. On Windows,
Kiro's shell commands run inside WSL, which by default can also reach your
Windows files and start Windows programs.

Import only projects you trust: import analysis sends project content to
Kiro, and installs, previews and Kiro's commands then run with your user
account's access.

## Kiro CLI Compatibility

By default, the app runs Kiro CLI without interaction and gives it a project agent in
Kiro's V2 agent format, whose path settings keep Kiro's file tools inside the
project folder. When the installed CLI offers `--agent-engine`, these runs
passes `--agent-engine v2` so that the V2 engine reads that agent. The app
refuses to run Kiro when it cannot read the CLI version, when a 3.x CLI does
not offer the V2 engine, or when the major version is newer than 3; import
analysis then uses the app's own project detection instead. The
project-folder limit was verified with Kiro CLI 2.29 to 2.31. Version and
engine detection was checked against Kiro CLI 3.5.0 and 3.6.0, but the folder
limit was not re-verified on 3.x. The Kiro CLI 3.6.0 help says that
`--trust-tools` trusts a tool "on any path it would ask about, outside the
workspace too", so on 3.x Kiro's file tools are not guaranteed to stay inside
the project, even with the engine pinned. Shell commands are never limited to
the project folder.

The optional V3 generation setting applies only to the first pass of new
builds and is stored in the builder's application settings, not in an
imported project. The builder requests a separate V3 profile with workspace
file access and no shell, MCP, or web tools. It does not pass a CLI tool-trust
or workspace-trust flag. Opting in selects this profile instead of the
configured default agent for initial generation. The builder's agent and
trust selections are retained for V2 operations, not copied to V3.
The builder does not disable your global Kiro hooks: any hooks Kiro runs
are separate from the model's file-tool permissions. The V3 option is
available when the native CLI advertises it; WSL stays on V2.
Follow-up operations start or continue a V2
conversation; they never resume the V3 session. The builder's own npm,
preview, and validation processes still run with your account's permissions.
