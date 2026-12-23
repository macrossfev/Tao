"""Read-only directory tree for the active Tao seat."""
import os
from pathlib import Path

from fastapi import HTTPException
from .webdav import HIDDEN_NAMES

ROOTS = (Path('/share'), Path('/app/workspace'))
MAX_ENTRIES = 500


def visible(name):
    return (bool(name) and not name.startswith('.') and name not in HIDDEN_NAMES
            and not name.endswith(('.age', '.sops')) and '\x00' not in name
            and '\\' not in name and os.fsencode(name).decode('utf-8', 'replace') == name)


def listing(pane, relative=''):
    cwd = Path(pane.get('cwd') or '')
    root = next((r for r in ROOTS if cwd != r and cwd.is_relative_to(r)), None)
    parts = relative.split('/') if relative else []
    if not root or not all(map(visible, cwd.relative_to(root).parts + tuple(parts))):
        raise HTTPException(403, '不在可显示的工作目录内')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    entries = []
    try:
        fd = os.open(root, flags)
        try:
            for part in (*cwd.relative_to(root).parts, *parts):
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            with os.scandir(fd) as it:
                for entry in it:
                    if not visible(entry.name):
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                    if is_dir or entry.is_file(follow_symlinks=False):
                        entries.append({'name': entry.name, 'directory': is_dir})
                        if len(entries) > MAX_ENTRIES:
                            break
        finally:
            os.close(fd)
    except OSError as exc:
        raise HTTPException(404, '目录不存在或不能读取') from exc
    entries.sort(key=lambda item: (not item['directory'], item['name'].casefold()))
    return {'pane_id': pane['pane_id'], 'cwd': str(cwd), 'entries': entries[:MAX_ENTRIES],
            'truncated': len(entries) > MAX_ENTRIES}
