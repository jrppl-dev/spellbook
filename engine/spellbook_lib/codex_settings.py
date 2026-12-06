"""Bounded Codex-only settings; never a general config.toml pass-through."""
from pathlib import Path
import re
from urllib.parse import urlsplit

from .render import RenderError


def validate_codex(value: object, path: Path) -> None:
    def reject(message):
        raise RenderError(f'{path}: Codex settings {message}')

    def table(item, allowed):
        if not isinstance(item, dict) or set(item) - allowed:
            reject(f'must be an object with only {sorted(allowed)}')

    def string(item):
        if not isinstance(item, str) or not item or any(c in item for c in '\x00\r\n'):
            reject('must contain nonempty single-line strings')

    table(value, {'model', 'model_reasoning_effort', 'service_tier', 'agents', 'mcp_servers', 'tui'})
    for key in ('model', 'model_reasoning_effort', 'service_tier'):
        if key in value:
            string(value[key])
    if 'agents' in value:
        table(value['agents'], {'default_subagent_model', 'default_subagent_reasoning_effort'})
        for item in value['agents'].values():
            string(item)
    if 'tui' in value:
        # Built-in footer item IDs only; custom status line providers run an MCP server and stay out.
        table(value['tui'], {'status_line'})
        items = value['tui'].get('status_line')
        if (not isinstance(items, list) or not items
                or not all(isinstance(item, str) and re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', item) for item in items)):
            reject('tui.status_line must be a nonempty list of item IDs')
    if 'mcp_servers' not in value:
        return
    if not isinstance(value['mcp_servers'], dict):
        reject('mcp_servers must be an object')
    for name, server in value['mcp_servers'].items():
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', name):
            reject('invalid MCP server name')
        table(server, {'command', 'args', 'url', 'env'})
        if ('command' in server) == ('url' in server):
            reject('MCP requires exactly one of command or url')
        if 'command' in server:
            string(server['command'])
            if not re.fullmatch(r'[a-zA-Z0-9_./+\-]+', server['command']):
                reject('MCP command must be an executable, with arguments in args')
            # Direct-command schema check only; this does not sandbox executables.
            if Path(server['command']).name in {
                    'sh', 'bash', 'zsh', 'dash', 'fish', 'cmd', 'powershell', 'pwsh',
                    'env', 'xargs', 'nohup', 'nice', 'timeout', 'stdbuf', 'sudo', 'doas'}:
                reject('MCP direct command may not be a shell or a listed process wrapper')
        if 'args' in server:
            if 'command' not in server or not isinstance(server['args'], list):
                reject('MCP args requires command and a list of strings')
            for arg in server['args']:
                string(arg)
        if 'url' in server:
            string(server['url'])
            url = urlsplit(server['url'])
            if (not url.hostname or url.username or url.password
                    or not (url.scheme == 'https' or
                            (url.scheme == 'http' and url.hostname in {'localhost', '127.0.0.1', '::1'}))):
                reject('MCP url requires HTTPS, or HTTP on localhost, 127.0.0.1 or ::1, without embedded credentials')
        if 'env' in server:
            if 'command' not in server or not isinstance(server['env'], dict):
                reject('MCP env requires command and an object of strings')
            for key, item in server['env'].items():
                if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
                    reject('invalid MCP environment variable name')
                string(item)
