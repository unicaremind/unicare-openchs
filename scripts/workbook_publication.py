"""Cooperating XLSX readers reject incomplete multi-file publications.

Flat files are kept for compatibility. This is not an atomic snapshot for raw
filesystem readers: callers must hold publication_guard across related reads.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from bounded_json import bounded_json_loads


PENDING = '.xlsx-publication-pending'
MAX_JOURNAL_BYTES = 64 * 1024
TEMP_OWNER = '.xlsx-temporary-owner'
MAX_CLEANUP_ENTRIES = 1024
MAX_TEMP_ENTRIES = 64


def _mark_temporary(directory, kind):
    with (directory / TEMP_OWNER).open('xb') as stream:
        stream.write(f'openchs-xlsx-temporary:v1:{kind}\n'.encode('ascii'))
        stream.flush()
        os.fsync(stream.fileno())


@contextmanager
def batch_directory(out):
    """Parent lease protects staging throughout generation and publication."""
    with tempfile.TemporaryDirectory(dir=out, prefix='.xlsx-batch-') as directory:
        staged = Path(directory)
        with publication_guard(staged):
            try:
                _mark_temporary(staged, 'batch')
                yield staged
            finally:
                # Keep the lease until deletion finishes, including on failure.
                shutil.rmtree(staged)


@contextmanager
def publication_guard(directory, *, exclusive=False):
    import fcntl
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(directory, flags)
    try:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        try:
            fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('workbook publication busy; retry after the current reader or writer finishes') from error
        if not exclusive and os.path.lexists(Path(directory) / PENDING):
            raise RuntimeError('incomplete workbook publication; rerun inspect_workbooks.py')
        yield descriptor
    finally:
        os.close(descriptor)


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _read_journal(out, allow_legacy):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(out / PENDING, flags), 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('invalid workbook publication marker')
        data = stream.read(MAX_JOURNAL_BYTES + 1)
    if len(data) > MAX_JOURNAL_BYTES:
        raise ValueError('workbook recovery journal exceeds byte limit')
    if data == b'Incomplete XLSX publication; rerun inspect_workbooks.py.\n':
        if allow_legacy:
            return None
        raise ValueError('legacy workbook publication marker requires a full rebuild')
    journal = bounded_json_loads(data, source='workbook recovery journal')
    if (not isinstance(journal, dict) or set(journal) != {'version', 'backup', 'files'} or
            type(journal['version']) is not int or journal['version'] != 1 or
            not isinstance(journal['backup'], str) or
            not re.fullmatch(r'\.xlsx-rollback-[a-z0-9_]{8}', journal['backup']) or
            not isinstance(journal['files'], list) or not 3 <= len(journal['files']) <= 34):
        raise ValueError('invalid workbook recovery journal')
    names = set()
    for entry in journal['files']:
        if (not isinstance(entry, dict) or set(entry) != {'name', 'existed'} or
                type(entry['existed']) is not bool or not isinstance(entry['name'], str)):
            raise ValueError('invalid workbook recovery entry')
        name = entry['name']
        if (not name or len(name.encode('utf-8')) > 255 or Path(name).name != name or '\\' in name or
                name in names or (name not in ('README.md', 'inventory.json') and not name.endswith('.cells.jsonl'))):
            raise ValueError('invalid workbook recovery artifact name')
        names.add(name)
    if not {'README.md', 'inventory.json'} <= names:
        raise ValueError('incomplete workbook recovery artifact list')
    return journal


def _restore(out, backup, entries):
    # Validate the entire backup before modifying any destination. Keep originals
    # linked in the backup so a second process can replay an interrupted restore.
    if not stat.S_ISDIR(backup.lstat().st_mode):
        raise ValueError('workbook recovery requires a real backup directory')
    for entry in entries:
        source = backup / entry['name']
        if entry['existed']:
            if not stat.S_ISREG(source.lstat().st_mode):
                raise ValueError('workbook recovery requires regular backup files')
        elif os.path.lexists(source):
            raise ValueError('unexpected file in workbook recovery backup')
    for entry in reversed(entries):
        target = out / entry['name']
        if entry['existed']:
            source = backup / entry['name']
            # An untouched or previously restored hard link needs no replacement.
            if os.path.lexists(target):
                current, original = target.lstat(), source.lstat()
                if (current.st_dev, current.st_ino) == (original.st_dev, original.st_ino):
                    continue
            temporary = backup / '.restore'
            temporary.unlink(missing_ok=True)
            try:
                os.link(source, temporary, follow_symlinks=False)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        else:
            target.unlink(missing_ok=True)


def _recover_locked(out, directory_fd, allow_legacy=False):
    if not os.path.lexists(out / PENDING):
        return False
    journal = _read_journal(out, allow_legacy)
    if journal is None:
        return False
    backup = out / journal['backup']
    _restore(out, backup, journal['files'])
    os.fsync(directory_fd)
    (out / PENDING).unlink()
    os.fsync(directory_fd)
    shutil.rmtree(backup)
    return True


def recover_publication(out, *, allow_legacy=False):
    """Replay a durable journal under the same lock used by readers/writers."""
    with publication_guard(out, exclusive=True) as directory_fd:
        return _recover_locked(out, directory_fd, allow_legacy)


def _owned_contents(directory, kind):
    """Conservative ownership check; unknown, nested or linked content is kept."""
    marker = directory / TEMP_OWNER
    try:
        descriptor = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    with os.fdopen(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return False
        if stream.read(128) != f'openchs-xlsx-temporary:v1:{kind}\n'.encode('ascii'):
            return False
    with os.scandir(directory) as entries:
        for count, entry in enumerate(entries, 1):
            allowed = (entry.name in {TEMP_OWNER, 'README.md', 'inventory.json'} or
                       entry.name.endswith('.cells.jsonl'))
            if kind == 'rollback':
                allowed = allowed or entry.name in {'journal.json', '.restore'}
            else:
                allowed = allowed or bool(re.fullmatch(r'\.xlsx-inventory-[a-z0-9_]{8}', entry.name))
            if count > MAX_TEMP_ENTRIES or not allowed or not stat.S_ISREG(entry.stat(follow_symlinks=False).st_mode):
                return False
    return True


def cleanup_temporary(out):
    """Delete only owned, unleased directories not referenced by recovery.

    Call explicitly; never infer that a directory is dead from its age or PID.
    Legacy/damaged pending markers block cleanup because ownership is uncertain.
    """
    import fcntl
    report = {'removed': [], 'active': 0, 'recovery': 0, 'unmanaged': 0}
    with publication_guard(out, exclusive=True) as directory_fd:
        protected = None
        if os.path.lexists(out / PENDING):
            protected = _read_journal(out, allow_legacy=False)['backup']
            if not stat.S_ISDIR((out / protected).lstat().st_mode):
                raise ValueError('workbook cleanup requires a real recovery backup directory')
        candidates = []
        # Finish the bounded root scan before performing any deletion.
        with os.scandir(out) as entries:
            for count, entry in enumerate(entries, 1):
                if count > MAX_CLEANUP_ENTRIES:
                    raise ValueError('workbook cleanup directory entry limit exceeded')
                match = re.fullmatch(r'\.xlsx-(batch|rollback)-[a-z0-9_]{8}', entry.name)
                if match:
                    candidates.append((entry.name, match[1]))
        for name, kind in sorted(candidates):
            if name == protected:
                report['recovery'] += 1
                continue
            path = out / name
            try:
                descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            except OSError:
                report['unmanaged'] += 1
                continue
            try:
                if os.fstat(descriptor).st_dev != os.fstat(directory_fd).st_dev:
                    report['unmanaged'] += 1
                    continue
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    report['active'] += 1
                    continue
                if not _owned_contents(path, kind):
                    report['unmanaged'] += 1
                    continue
                shutil.rmtree(path)
                report['removed'].append(name)
            finally:
                os.close(descriptor)
        os.fsync(directory_fd)
    return report


def publish_batch(staged, out, names):
    """Mark before replacing; only a complete, synced batch clears the marker.

    A caught replacement/sync error restores a previously clean batch. If the
    rollback fails, or the process dies, guarded readers fail closed. A rebuild
    may replace an incomplete batch; that incomplete baseline is never unblocked
    by rollback. Readers that bypass the guard remain outside this protocol.
    """
    artifacts = sorted(names) + ['README.md', 'inventory.json']
    if any(Path(name).name != name for name in artifacts) or len(set(artifacts)) != len(artifacts):
        raise ValueError('invalid workbook publication artifact names')
    with publication_guard(out, exclusive=True) as directory_fd:
        _recover_locked(out, directory_fd, allow_legacy=True)
        # Sync complete staged files before exposing any replacements.
        for name in artifacts:
            descriptor = os.open(staged / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                    raise ValueError('workbook publication requires regular artifacts')
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        marker = out / PENDING
        was_pending = os.path.lexists(marker)
        if was_pending:
            if not stat.S_ISREG(marker.lstat().st_mode):
                raise ValueError('invalid workbook publication marker')
        backup = Path(tempfile.mkdtemp(dir=out, prefix='.xlsx-rollback-'))
        try:
            _mark_temporary(backup, 'rollback')
            entries = []
            if not was_pending:
                # Hard links retain original bytes/mode without an unbounded copy.
                # All participants must replace artifacts, never modify in place.
                for name in artifacts:
                    original = out / name
                    existed = os.path.lexists(original)
                    entries.append({'name': name, 'existed': existed})
                    if existed:
                        if not stat.S_ISREG(original.lstat().st_mode):
                            raise ValueError('workbook rollback requires regular existing artifacts')
                        os.link(original, backup / name, follow_symlinks=False)
                        descriptor = os.open(original, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                        try:
                            os.fsync(descriptor)
                        finally:
                            os.close(descriptor)
            if not was_pending:
                journal = {'version': 1, 'backup': backup.name, 'files': entries}
                # Install a complete journal atomically; a crash before this
                # point has not touched the published artifacts.
                journal_file = backup / 'journal.json'
                with journal_file.open('xb') as stream:
                    stream.write(json.dumps(journal, ensure_ascii=False).encode('utf-8'))
                    stream.flush()
                    os.fsync(stream.fileno())
                _sync_directory(backup)
                journal_file.replace(marker)
            # An existing marker may be from a failed run; sync its directory too.
            os.fsync(directory_fd)
            replaced = []
            try:
                for name in artifacts:
                    (staged / name).replace(out / name)
                    replaced.append(name)
                os.fsync(directory_fd)
            except OSError:
                if not was_pending:
                    try:
                        _restore(out, backup, [entry for entry in entries if entry['name'] in replaced])
                        os.fsync(directory_fd)
                    except OSError as recovery_error:
                        raise RuntimeError('workbook publication rollback failed; rerun inspect_workbooks.py') from recovery_error
                    marker.unlink()
                    os.fsync(directory_fd)
                raise
            marker.unlink()
            os.fsync(directory_fd)
        finally:
            # A pending journal owns its backup across process boundaries.
            if not os.path.lexists(marker) or was_pending:
                shutil.rmtree(backup)
