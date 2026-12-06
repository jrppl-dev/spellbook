#!/usr/bin/env python3
"""Print a SHA-256 digest of a directory tree for pinning third-party skills.

Covers every entry: directories, regular files (path, owner-executable bit, content) and symlinks (path, target).
Any other file type, an unreadable entry or a missing directory is an error (exit 2), never a partial hash.
Names are hashed as bytes, so spaces, newlines and invalid UTF-8 cannot make an entry drop out. .DS_Store is ignored.
"""
import hashlib
import os
import stat
import sys

VERSION = b'spell-tree-v2\n'
IGNORED = {'.DS_Store'}


def digest_of(root):
    if not os.path.isdir(root) or os.path.islink(root):
        raise ValueError('not a directory: %s' % root)
    records = []
    def unreadable(error):
        raise error   # os.walk skips a directory it cannot list unless told otherwise

    for current, dirs, files in os.walk(os.fsencode(root), onerror=unreadable, followlinks=False):
        names = sorted(dirs + files)
        for name in names:
            if name.decode('utf-8', 'surrogateescape') in IGNORED:
                continue
            path = os.path.join(current, name)
            relative = os.path.relpath(path, os.fsencode(root))
            mode = os.lstat(path).st_mode
            if stat.S_ISLNK(mode):
                records.append(b'l\0' + relative + b'\0' + os.readlink(path))
            elif stat.S_ISDIR(mode):
                records.append(b'd\0' + relative)
            elif stat.S_ISREG(mode):
                with open(path, 'rb') as stream:
                    content = hashlib.sha256(stream.read()).hexdigest().encode()
                records.append((b'x' if mode & stat.S_IXUSR else b'f') + b'\0' + relative + b'\0' + content)
            else:
                raise ValueError('unsupported file type: %s' % os.fsdecode(path))
        dirs.sort()
    hasher = hashlib.sha256(VERSION)
    for record in sorted(records):
        hasher.update(len(record).to_bytes(8, 'big') + record)
    return hasher.hexdigest()


def main(argv):
    if len(argv) != 2:
        print('usage: tree-sha.py <directory>', file=sys.stderr)
        return 2
    try:
        print(digest_of(argv[1]))
    except (OSError, ValueError) as error:
        print('tree-sha: %s' % error, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
