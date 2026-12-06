#!/usr/bin/env python3
"""Adapt native Codex tool payloads to the existing guard subprocess protocol.

See the [guards threat model](../../../docs/guards-threat-model.md) for coverage and accepted limits.
"""
import json
from pathlib import Path
import subprocess
import shlex
import sys


def main():
    try:
        guard = Path(sys.argv[1]).resolve()
        payload = json.load(sys.stdin)
        data = payload['tool_input']
        if payload['tool_name'] == 'apply_patch':
            patch = data if isinstance(data, str) else data.get('command', data.get('input'))
            if not isinstance(patch, str):
                raise ValueError('patch must be text')
            paths = []
            for line in patch.splitlines():
                marker = line.strip()
                if marker.startswith(('*** Add File: ', '*** Update File: ',
                                      '*** Delete File: ', '*** Move to: ')):
                    path = marker.split(': ', 1)[1].strip()
                    if not path:
                        raise ValueError('empty patch path')
                    paths.append(path)
                elif marker.startswith('***') and marker not in ('*** Begin Patch', '*** End Patch', '*** End of File'):
                    raise ValueError('unknown patch marker')
            if not paths:
                raise ValueError('patch has no paths')
            inputs = [dict(payload, tool_input={'file_path': path}) for path in paths]
        else:
            if payload['tool_name'] == 'write_stdin':
                command = data.get('chars', '')
            else:
                command = data.get('cmd', data.get('command'))
            if payload['tool_name'] == 'local_shell' and isinstance(command, list):
                command = shlex.join(command)
            if not isinstance(command, str):
                raise ValueError('command must be text')
            cwd = Path(payload['cwd'])
            if data.get('workdir'):
                cwd = (cwd / data['workdir']).resolve()
            inputs = [dict(payload, cwd=str(cwd), tool_input={'command': command})]
        executable = ['sh'] if guard.suffix == '.sh' else [sys.executable, '-I']
        for value in inputs:
            result = subprocess.run([*executable, str(guard)], input=json.dumps(value), text=True)
            if result.returncode:
                return 2
        return 0
    except Exception:
        print('codex-hook: invalid input or guard fault; tool blocked', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
