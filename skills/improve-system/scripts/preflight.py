"""Read-only review fingerprints and target checks for improve-system."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys


class CheckError(ValueError):
    """The input or observed state cannot establish a match."""


def require(condition, reason):
    if not condition:
        raise CheckError(reason)


def canonical_path(path):
    require(
        isinstance(path, str)
        and path.startswith('/')
        and all(part not in {'', '.', '..'} for part in path.split('/')[1:]),
        'expected an exact absolute path with no empty, dot, or dot-dot components',
    )
    return Path(path)


@contextmanager
def target_parent(path):
    require(
        os.name == 'posix'
        and hasattr(os, 'O_NOFOLLOW')
        and hasattr(os, 'O_DIRECTORY')
        and os.open in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks,
        'safe local path inspection is unavailable on this host',
    )
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    try:
        for component in path.parts[1:-1]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def identity(info):
    return {'device': info.st_dev, 'inode': info.st_ino}


def file_state(info):
    require(stat.S_ISREG(info.st_mode), 'target is not a regular file')
    require(info.st_nlink == 1, 'file has multiple links or no stable directory entry')
    return {
        'identity': identity(info),
        'mode': stat.S_IMODE(info.st_mode),
        'ctime_ns': info.st_ctime_ns,
    }


def stat_target(fd, name):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


@contextmanager
def regular_file(fd, name, before):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), 'rb') as file:
        require(file_state(os.fstat(file.fileno())) == before, 'file changed while opening')
        yield file
        require(file_state(os.fstat(file.fileno())) == before, 'file changed while reading')


def hash_file(fd, name, before):
    digest = hashlib.sha256()
    with regular_file(fd, name, before) as file:
        for block in iter(lambda: file.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def snapshot(raw_path):
    path = canonical_path(raw_path)
    with target_parent(path) as fd:
        parent = identity(os.fstat(fd))
        info = stat_target(fd, path.name)
        if info is None:
            state = {'exists': False, 'type': 'missing', 'sha256': None}
        else:
            state = file_state(info)
            state.update(exists=True, type='regular', sha256=hash_file(fd, path.name, state))

    # Resolve again from the root to catch replaced parents and leaf entries.
    with target_parent(path) as fd:
        require(identity(os.fstat(fd)) == parent, 'parent changed during inspection')
        current = stat_target(fd, path.name)
        if info is None:
            require(current is None, 'missing target appeared during inspection')
        else:
            require(
                current is not None and file_state(current) == file_state(info),
                'target changed during inspection',
            )
    return {'parent_identity': parent, **state}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'record contains a duplicate JSON key')
        result[key] = value
    return result


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def positive_version(value):
    return type(value) is int and value > 0


def text_value(value):
    return isinstance(value, str) and bool(value.strip())


def number(value):
    return type(value) is int


def valid_identity(value):
    return (
        isinstance(value, dict)
        and set(value) == {'device', 'inode'}
        and all(number(item) and item >= 0 for item in value.values())
    )


def is_digest(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def expected_state(target):
    reviewed = target.get('reviewed')
    require(isinstance(reviewed, dict), 'target lacks a reviewed state')
    require(valid_identity(reviewed.get('parent_identity')), 'target lacks reviewed parent identity')
    state = {key: reviewed.get(key) for key in ('exists', 'type', 'sha256', 'parent_identity')}
    if reviewed.get('exists') is False:
        require(
            state['type'] == 'missing' and 'sha256' in reviewed and state['sha256'] is None
            and all(reviewed.get(key) is None for key in ('identity', 'mode', 'ctime_ns')),
            'invalid reviewed missing state',
        )
    else:
        require(
            state['exists'] is True and state['type'] == 'regular' and is_digest(state['sha256']),
            'invalid reviewed regular state',
        )
        require(valid_identity(reviewed.get('identity')), 'target lacks reviewed file identity')
        require(number(reviewed.get('mode')) and 0 <= reviewed['mode'] <= 0o7777,
                'target lacks reviewed file mode')
        require(number(reviewed.get('ctime_ns')), 'target lacks reviewed file change time')
        state.update({key: reviewed[key] for key in ('identity', 'mode', 'ctime_ns')})
    return state


# Application status, tests actually executed, and rollback outcomes can evolve
# independently of the immutable fields shown for approval.
PROPOSAL_REVIEW_FIELDS = (
    'id', 'version', 'fingerprint', 'problem', 'evidence', 'behavior', 'scope',
    'change', 'tradeoffs',
)
TARGET_REVIEW_FIELDS = ('path', 'scope', 'reviewed', 'proposed_sha256')


def review_payload(record, proposal):
    targets = proposal.get('targets')
    require(isinstance(targets, list) and targets, 'proposal needs reviewed targets')
    require(text_value(proposal.get('scope')), 'proposal lacks a reviewed scope')
    require(text_value(proposal.get('change')), 'proposal lacks a reviewed change')
    seen = set()
    target_reviews = []
    for target in targets:
        require(isinstance(target, dict), 'invalid target')
        path = target.get('path')
        canonical_path(path)
        require(path not in seen, 'proposal repeats a target path')
        seen.add(path)
        require(text_value(target.get('scope')), 'target lacks a reviewed scope')
        expected_state(target)
        proposed_hash = target.get('proposed_sha256')
        require(proposed_hash is None or is_digest(proposed_hash), 'invalid proposed file hash')
        target_reviews.append({key: target.get(key) for key in TARGET_REVIEW_FIELDS})

    verification = proposal.get('verification', {})
    rollback = proposal.get('rollback', {})
    require(isinstance(verification, dict) and isinstance(rollback, dict),
            'invalid verification or rollback record')
    return {
        'schema_version': record['schema_version'],
        'review_id': record['review_id'],
        'selection_scope': record['scope'],
        'proposal': {key: proposal.get(key) for key in PROPOSAL_REVIEW_FIELDS},
        'targets': target_reviews,
        'verification': {key: verification.get(key) for key in ('input', 'expected', 'forbidden', 'method')},
        'rollback_method': rollback.get('method'),
    }


def finite_number(value):
    number = float(value)
    require(math.isfinite(number), 'nonfinite JSON number')
    return number


def check_depth(value, depth=0):
    # The JSON decoder's own recursion limit varies across Python versions.
    if isinstance(value, (dict, list)):
        require(depth < 128, 'review record exceeds 128 nested containers')
        for child in value.values() if isinstance(value, dict) else value:
            check_depth(child, depth + 1)


def read_record(record_path):
    """Bound the read and bind the document to this directory entry."""
    path = canonical_path(record_path)
    with target_parent(path) as fd:
        parent = identity(os.fstat(fd))
        info = stat_target(fd, path.name)
        require(info is not None, 'review record is missing')
        state = file_state(info)
        limit = 16 * 1024 * 1024
        require(info.st_size <= limit, 'review record exceeds 16 MiB')
        with regular_file(fd, path.name, state) as file:
            raw = file.read(limit + 1)
            require(len(raw) == info.st_size, 'review record changed during read')
    with target_parent(path) as fd:
        current = stat_target(fd, path.name)
        require(identity(os.fstat(fd)) == parent and current is not None and file_state(current) == state,
                'review record changed during read')
    return raw, (parent, state, hashlib.sha256(raw).hexdigest())


def load_proposal(record_path, review_id, proposal_id, version):
    raw, observed = read_record(record_path)
    record = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object,
                        parse_constant=finite_number, parse_float=finite_number)
    check_depth(record)
    require(
        isinstance(record, dict) and number(record.get('schema_version'))
        and record['schema_version'] == 1,
        'unsupported review record schema',
    )
    require(text_value(review_id) and record.get('review_id') == review_id, 'review ID mismatch')
    selection = record.get('scope')
    require(
        isinstance(selection, dict)
        and text_value(selection.get('selection'))
        and text_value(selection.get('project_or_chat_key')),
        'record lacks its selected scope',
    )
    proposals = record.get('proposals')
    require(isinstance(proposals, list) and all(isinstance(item, dict) for item in proposals),
            'invalid proposal list')
    matches = [item for item in proposals if item.get('id') == proposal_id]
    require(text_value(proposal_id) and len(matches) == 1, 'expected one matching proposal ID')
    proposal = matches[0]
    current_version = proposal.get('version')
    require(positive_version(current_version) and current_version == version,
            'current proposal version mismatch')
    return record, proposal, observed


def require_recorded_approval(proposal, digest):
    events = proposal.get('events')
    require(isinstance(events, list), 'proposal lacks its event history')
    phase = None
    for event in events:
        require(isinstance(event, dict) and positive_version(event.get('version')),
                'invalid event version')
        version = event['version']
        require(version <= proposal['version'], 'event names a future proposal version')
        if version != proposal['version']:
            continue
        state = event.get('state')
        if state == 'proposed' and phase is None:
            phase = state
        elif state == 'approved' and phase == 'proposed':
            require(text_value(event.get('source')), 'approval event lacks a user decision reference')
            require(event.get('review_digest') == digest, 'approval event review digest mismatch')
            phase = state
        else:
            raise CheckError('current version must be proposed then approved once and remain pending')
    require(phase == 'approved', 'no pending approval event for the selected version')
    for target in proposal['targets']:
        require(target.get('applied') is None
                and target.get('application_status', 'not_applied') == 'not_applied'
                and target.get('rollback_status', 'not_requested') == 'not_requested',
                'target is not pending, reconcile application and rollback evidence')


def inspect_targets(targets):
    errors = []
    for target in targets:
        path = target['path']
        try:
            expected = expected_state(target)
            actual = snapshot(path)
            changed = [key for key in expected.keys() | actual.keys()
                       if expected.get(key) != actual.get(key)]
            if changed:
                errors.append({'path': path, 'error': 'changed: ' + ', '.join(sorted(changed))})
        except (OSError, ValueError) as problem:
            errors.append({'path': path, 'error': str(problem)})
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    capture = commands.add_parser('snapshot', help='capture reviewed state for one exact local path')
    capture.add_argument('path')
    for name, help_text in (
        ('review', 'verify reviewed targets and produce the fingerprint to show for approval'),
        ('check', 'compare the approved fingerprint, recorded decision, and current target state'),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument('record', help='exact absolute path to the private review record')
        command.add_argument('--review-id', required=True)
        command.add_argument('--proposal-id', required=True)
        command.add_argument('--version', required=True, type=int)
        if name == 'check':
            command.add_argument('--review-digest', required=True, help='fingerprint saved from the actual review')
    args = parser.parse_args(argv)

    try:
        if args.command == 'snapshot':
            print(encode(snapshot(args.path)))
            return 0

        record, proposal, observed = load_proposal(args.record, args.review_id, args.proposal_id, args.version)
        payload = review_payload(record, proposal)
        digest = hashlib.sha256(encode(payload).encode('ascii')).hexdigest()
        if args.command == 'check':
            require(is_digest(args.review_digest) and digest == args.review_digest,
                    'reviewed scope, change, or target record differs from the approved fingerprint')
            require_recorded_approval(proposal, digest)

        errors = inspect_targets(proposal['targets'])
        if errors:
            print(encode({'status': 'blocked', 'errors': errors}), file=sys.stderr)
            return 1

        # A large target may have taken time to hash. A newer decision wins.
        require(read_record(args.record)[1] == observed, 'review record changed during target checks')

        print(encode({
            'status': 'matched' if args.command == 'check' else 'review_ready',
            'review_id': args.review_id,
            'proposal_id': args.proposal_id,
            'version': args.version,
            'review_digest': digest,
            'targets_checked': len(proposal['targets']),
        }))
        return 0
    except (OSError, ValueError, RecursionError) as problem:
        print(json.dumps({'status': 'blocked', 'error': str(problem)}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
