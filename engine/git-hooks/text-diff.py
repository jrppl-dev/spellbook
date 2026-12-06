#!/usr/bin/env python3
"""Keep only diff blocks whose destination blob has no NUL, ignoring attributes."""
import ast
import os
import re
from pathlib import Path
import subprocess
import sys


def destination(header):
    name = header.rstrip(b'\n').removesuffix(b'\t')
    if name.startswith(b'"'):
        # Git's quoted paths use C escapes and octal bytes, including non-ASCII names.
        name = ast.literal_eval('b' + name.decode('ascii'))
    if not name.startswith(b'b/'):
        raise ValueError('unexpected destination prefix')
    return os.fsdecode(name[2:])


def main():
    revision, source = sys.argv[1:]
    blocks = re.split(br'(?m)^diff --git ', Path(source).read_bytes())
    for block in blocks[1:]:
        # Only file headers precede the first hunk; content may contain +++ itself.
        header = block.split(b'\n@@', 1)[0]
        target = next((line[4:] for line in header.split(b'\n')
                       if line.startswith(b'+++ ')), None)
        if target is None:
            continue  # A mode-only change has no added content.
        if re.search(br'(?m)^(?:new file mode|index [^\n]+) 160000$', header):
            continue  # Gitlinks are pointers, not superproject blobs.
        path = destination(target)
        blob = subprocess.check_output(['git', 'cat-file', '-p', revision + ':' + path])
        if b'\0' not in blob:
            sys.stdout.buffer.write(b'diff --git ' + block)


if __name__ == '__main__':
    main()
