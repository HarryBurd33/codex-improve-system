"""Synthetic CLI checks with real temporary files and approval records."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import importlib.util
import io
from contextlib import redirect_stdout, redirect_stderr

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills' / 'improve-system'
SCRIPT = SKILL / 'scripts' / 'preflight.py'


@unittest.skipUnless(os.name == 'posix', 'local preflight requires POSIX directory descriptors')
class PreflightTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.target = self.root / 'existing.md'
        self.target.write_bytes(b'')
        self.missing = self.root / 'new.md'
        self.record_file = self.root / 'review.json'
        self.record = json.loads((SKILL / 'templates' / 'record.json').read_text())
        self.record['review_id'] = 'fixture'
        self.proposal = self.record['proposals'][0]
        self.selection = ('--review-id', 'fixture', '--proposal-id', 'P-001', '--version', '1')
        for path in (self.target, self.missing):
            observed = self.success('snapshot', path)
            self.proposal['targets'].append({
                'path': str(path),
                'scope': 'project-local',
                'reviewed': {'snapshot': None, 'encoding': 'utf-8', **observed},
            })
        self.save()
        self.digest = self.success('review', self.record_file, *self.selection)['review_digest']

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)],
            capture_output=True,
            text=True,
            timeout=5,
        )

    def success(self, *args):
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return json.loads(result.stdout)

    def save(self):
        self.record_file.write_text(json.dumps(self.record), encoding='utf-8')

    def approve(self, digest=None):
        self.proposal['events'].append({
            'state': 'approved',
            'source': 'synthetic current decision',
            'version': 1,
            'review_digest': self.digest if digest is None else digest,
        })
        self.save()

    def check(self, expect_error=None):
        args = ('check', self.record_file, *self.selection, '--review-digest', self.digest)
        if expect_error is None:
            return self.success(*args)
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertIn(expect_error, result.stderr)
        return json.loads(result.stderr)

    def test_pending_approval_matches_exact_targets_and_does_not_write(self):
        self.approve()
        before = self.record_file.read_bytes()
        reviewed = self.proposal['targets']
        self.assertEqual(reviewed[0]['reviewed']['sha256'], hashlib.sha256(b'').hexdigest())
        self.assertIsNone(reviewed[1]['reviewed']['sha256'])
        result = self.check()
        self.assertEqual(result['status'], 'matched')
        self.assertEqual(result['targets_checked'], 2)
        self.assertEqual(self.record_file.read_bytes(), before)
        self.assertEqual(self.target.read_bytes(), b'')
        self.assertFalse(self.missing.exists())

    def test_created_empty_target_is_drift_and_other_target_is_unchanged(self):
        self.approve()
        self.missing.touch()
        result = self.check('exists')
        self.assertEqual([item['path'] for item in result['errors']], [str(self.missing)])
        self.assertEqual(self.target.read_bytes(), b'')

    def test_all_changed_targets_are_reported_and_untouched(self):
        self.approve()
        self.target.write_bytes(b'external edit')
        self.missing.touch()
        result = self.check('sha256')
        self.assertEqual({item['path'] for item in result['errors']}, {str(self.target), str(self.missing)})
        self.assertEqual(self.target.read_bytes(), b'external edit')
        self.assertEqual(self.missing.read_bytes(), b'')

    def test_same_bytes_replaced_file_is_drift(self):
        self.approve()
        replacement = self.root / 'replacement'
        replacement.touch()
        replacement.replace(self.target)
        self.check('identity')

    def test_mode_only_change_is_drift(self):
        self.approve()
        self.target.chmod(0o700)
        self.check('mode')

    def test_symlink_leaf_is_blocked(self):
        self.approve()
        self.target.unlink()
        self.target.symlink_to(self.missing)
        self.check('not a regular file')

    def test_symlink_ancestor_is_blocked_even_with_original_target(self):
        folder = self.root / 'child'
        folder.mkdir()
        existing = folder / 'existing.md'
        existing.touch()
        self.proposal['targets'][0].update(path=str(existing), reviewed=self.success('snapshot', existing))
        self.save()
        self.digest = self.success('review', self.record_file, *self.selection)['review_digest']
        self.approve()
        moved = self.root / 'moved'
        folder.rename(moved)
        folder.symlink_to(moved, target_is_directory=True)
        result = self.check('blocked')
        self.assertEqual([item['path'] for item in result['errors']], [str(existing)])

    def test_symlink_record_is_blocked(self):
        self.approve()
        moved = self.root / 'moved.json'
        self.record_file.rename(moved)
        self.record_file.symlink_to(moved)
        self.check('not a regular file')

    def test_changed_parent_for_missing_target_is_drift(self):
        folder = self.root / 'child'
        folder.mkdir()
        missing = folder / 'missing.md'
        self.proposal['targets'][1].update(path=str(missing), reviewed=self.success('snapshot', missing))
        self.save()
        self.digest = self.success('review', self.record_file, *self.selection)['review_digest']
        self.approve()
        folder.rename(self.root / 'moved')
        folder.mkdir()
        self.check('parent_identity')

    def test_selection_scope_and_target_scope_are_bound(self):
        self.approve()
        self.record['scope']['selection'] = 'C'
        self.save()
        self.check('differs from the approved fingerprint')
        self.record['scope']['selection'] = 'A'
        self.proposal['targets'][0]['scope'] = 'global'
        self.save()
        self.check('differs from the approved fingerprint')

    def test_target_path_and_diff_are_bound(self):
        self.approve()
        target = self.proposal['targets'][0]
        original = target['path']
        target['path'] = str(self.root / 'other.md')
        self.save()
        self.check('differs from the approved fingerprint')
        target['path'] = original
        self.proposal['change'] = 'unreviewed patch'
        self.save()
        self.check('differs from the approved fingerprint')

    def test_prior_version_and_unrecorded_approval_are_blocked(self):
        self.check('no pending approval event')
        self.approve()
        self.proposal['version'] = 2
        self.save()
        self.check('current proposal version mismatch')

    def test_approval_without_review_digest_is_blocked(self):
        self.approve(digest='0' * 64)
        self.check('approval event review digest mismatch')

    def test_rejected_applied_verified_and_rolled_back_versions_are_blocked(self):
        self.approve()
        for state in ('rejected', 'applied', 'verified', 'rolled_back'):
            with self.subTest(state=state):
                self.proposal['events'].append({'state': state, 'version': 1})
                self.save()
                self.check('remain pending')
                self.proposal['events'].pop()

    def test_missing_reviewed_identity_is_blocked(self):
        del self.proposal['targets'][0]['reviewed']['identity']
        self.save()
        self.check('lacks reviewed file identity')

    def test_duplicate_record_keys_are_blocked(self):
        record = json.dumps(self.record)
        self.record_file.write_text('{"schema_version": 1,' + record[1:], encoding='utf-8')
        self.check('duplicate JSON key')

    def test_relative_and_noncanonical_paths_are_blocked(self):
        for path in ('existing.md', str(self.root) + '/./existing.md'):
            with self.subTest(path=path):
                result = self.run_cli('snapshot', path)
                self.assertEqual(result.returncode, 1)
                self.assertIn('exact absolute path', result.stderr)

    def test_preexisting_hard_link_is_not_independently_editable(self):
        alias = self.root / 'other-owner.md'
        os.link(self.target, alias)
        for name in (alias, self.target):
            result = self.run_cli('snapshot', name)
            self.assertEqual(result.returncode, 1)
            self.assertIn('multiple links', result.stderr)
            self.assertEqual(result.stdout, '')
        self.assertEqual(alias.read_bytes(), b'')

    def test_hard_link_record_is_blocked(self):
        self.approve()
        os.link(self.record_file, self.root / 'another-review.json')
        self.check('multiple links')

    def test_mixed_application_state_cannot_reuse_pending_approval(self):
        self.approve()
        for key, value in (('application_status', 'applied'), ('applied', {'exists': True}),
                           ('rollback_status', 'rolled_back')):
            with self.subTest(key=key):
                target = self.proposal['targets'][0]
                target[key] = value
                self.save()
                self.check('not pending')
                del target[key]

    def test_template_pending_fields_keep_the_same_digest(self):
        self.approve()
        self.proposal['targets'][0].update(applied=None, application_status='not_applied',
                                           rollback_status='not_requested')
        self.save()
        self.assertEqual(self.check()['status'], 'matched')

    def test_replaced_record_during_target_checks_is_detected(self):
        self.approve()
        spec = importlib.util.spec_from_file_location('preflight_fixture', SCRIPT)
        helper = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, 'dont_write_bytecode', True):
            spec.loader.exec_module(helper)
        inspect = helper.inspect_targets

        def replace_record(targets):
            result = inspect(targets)
            self.proposal['events'].append({'state': 'rejected', 'version': 1})
            next_record = self.root / 'replacement.json'
            next_record.write_text(json.dumps(self.record), encoding='utf-8')
            next_record.replace(self.record_file)
            return result

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(helper, 'inspect_targets', replace_record), redirect_stdout(out), redirect_stderr(err):
            result = helper.main(['check', str(self.record_file), *self.selection, '--review-digest', self.digest])
        self.assertEqual(result, 1)
        self.assertEqual(out.getvalue(), '')
        self.assertIn('record changed', err.getvalue())

    def test_nonfinite_decision_record_and_excessive_nesting_fail_cleanly(self):
        self.approve()
        for value in ('NaN', '1e9999', '[' * 2000 + ']' * 2000):
            with self.subTest(value=value[:8]):
                self.record_file.write_text('{"extra":' + value + ',' + json.dumps(self.record)[1:])
                result = self.check('blocked')
                self.assertEqual(result['status'], 'blocked')

    def test_oversized_private_record_is_blocked_before_decoding(self):
        self.approve()
        with self.record_file.open('ab') as stream:
            stream.truncate(16 * 1024 * 1024 + 1)
        self.check('16 MiB')


if __name__ == '__main__':
    unittest.main()
