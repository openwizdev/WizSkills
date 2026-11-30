import gzip
import hashlib
import os
from pathlib import Path
import posixpath
import re
import shutil
import stat
import subprocess
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile
import zlib

SOURCE = re.compile(r'github:([a-zA-Z0-9-]+)/([a-zA-Z0-9_.-]+)@([^@\s]+)')
OID = re.compile(r'[0-9a-f]{40}')


class FetchError(Exception):
    @property
    def reason(self):
        return str(self)


def tree_object(kind, size):
    return hashlib.sha1(f'{kind} {size}\0'.encode(), usedforsecurity=False)


def tree_id(root):
    rows = []
    for path in root.iterdir():
        mode = path.lstat().st_mode
        name = os.fsencode(path.name)
        if stat.S_ISDIR(mode):
            rows.append((name + b'/', b'40000', name, tree_id(path)))
        elif stat.S_ISLNK(mode):
            link = os.fsencode(os.readlink(path))
            blob = tree_object('blob', len(link))
            blob.update(link)
            rows.append((name, b'120000', name, blob.digest()))
        elif stat.S_ISREG(mode):
            with path.open('rb') as source:
                blob = tree_object('blob', os.fstat(source.fileno()).st_size)
                for part in iter(lambda: source.read(1024 * 1024), b''):
                    blob.update(part)
            rows.append((name, b'100755' if mode & stat.S_IXUSR else b'100644', name, blob.digest()))
        else:
            raise FetchError('source-unavailable')
    data = b''.join(mode + b' ' + name + b'\0' + digest for _, mode, name, digest in sorted(rows))
    tree = tree_object('tree', len(data))
    tree.update(data)
    return tree.digest()


def checked(root, expected):
    if root.is_symlink() or not root.is_dir():
        raise FetchError('source-unavailable')
    if tree_id(root).hex() != expected:
        raise FetchError('tree-mismatch')
    return root


def archive_parts(name):
    parts = name.split('/')
    if any(part in {'', '.', '..'} or '\\' in part or ':' in part for part in parts):
        raise FetchError('source-unavailable')
    return parts


def unpack(payload, checkout, commit):
    with gzip.GzipFile(fileobj=payload) as compressed, tarfile.open(fileobj=compressed, mode='r:') as archive:
        members = iter(archive)
        first = next(members, None)
        if first is None or not first.isdir() or len(archive_parts(first.name)) != 1:
            raise FetchError('source-unavailable')
        if archive.pax_headers.get('comment') != commit:
            raise FetchError('source-unavailable')
        seen = {first.name}
        for member in members:
            parts = archive_parts(member.name)
            if member.name in seen or parts[0] != first.name:
                raise FetchError('source-unavailable')
            seen.add(member.name)
            parent = checkout
            for part in parts[1:-1]:
                parent = parent / part
                if parent.is_symlink():
                    raise FetchError('source-unavailable')
                parent.mkdir(exist_ok=True)
            target = parent / parts[-1]
            if member.isdir() and not target.is_symlink():
                target.mkdir(exist_ok=True)
            elif member.isfile():
                with archive.extractfile(member) as source, target.open('xb') as out:
                    shutil.copyfileobj(source, out)
                target.chmod(0o700 if member.mode & stat.S_IXUSR else 0o600)
            elif member.issym():
                link = member.linkname
                resolved = posixpath.normpath(posixpath.join(*parts[1:-1], link))
                if '\\' in link or ':' in link or resolved.startswith(('/', '../')) or resolved == '..':
                    raise FetchError('source-unavailable')
                target.symlink_to(link)
            else:
                raise FetchError('source-unavailable')
        while compressed.read(1024 * 1024):
            pass


def cache_directory():
    base = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache')
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ('openwiz', 'skills-mcp'):
        base = base / name
        base.mkdir(mode=0o700, exist_ok=True)
        if base.is_symlink():
            raise FetchError('source-unavailable')
    return base


def fetch_checkout(source, tree):
    match = SOURCE.fullmatch(source)
    if not match or match[2] in {'.', '..'}:
        raise FetchError('invalid-source')
    owner, repo, commit = match.groups()
    if not OID.fullmatch(commit):
        raise FetchError('unpinned-commit')
    if tree is None:
        raise FetchError('missing-tree')
    if not OID.fullmatch(tree):
        raise FetchError('invalid-tree')

    try:
        cache = cache_directory()
        cached = cache / commit
        if cached.exists() or cached.is_symlink():
            return checked(cached, tree)
        with TemporaryDirectory(dir=cache) as temporary, TemporaryFile(dir=temporary) as payload:
            checkout = Path(temporary) / 'checkout'
            checkout.mkdir(mode=0o700)
            subprocess.run(
                ['gh', 'api', '--hostname', 'github.com', f'repos/{owner}/{repo}/tarball/{commit}'],
                stdin=subprocess.DEVNULL, stdout=payload, stderr=subprocess.DEVNULL,
                check=True, timeout=120,
            )
            payload.seek(0)
            unpack(payload, checkout, commit)
            checked(checkout, tree)
            if cached.exists() or cached.is_symlink():
                return checked(cached, tree)
            try:
                checkout.rename(cached)
            except OSError:
                if cached.exists() or cached.is_symlink():
                    return checked(cached, tree)
                raise
        return cached
    except (OSError, EOFError, ValueError, RecursionError, subprocess.SubprocessError, tarfile.TarError, zlib.error):
        raise FetchError('source-unavailable') from None
