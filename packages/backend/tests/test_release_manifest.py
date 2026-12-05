import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'weai' / 'releases'))
from release_manifest import (
    latest_release_version,
    load_release,
    load_releases,
    validate_release_build,
    validate_workspace_version_alignment,
)


def test_dev_has_no_notes():
    entry = load_release('dev')
    assert entry.released_at is None
    assert entry.sections == {}


def test_checked_in_version():
    entry = load_release('0.1.0')
    assert entry.released_at == date(2026, 11, 18)
    assert entry.sections['Added']


@pytest.mark.parametrize(
    'override',
    [
        {'released_at': '2026-02-30'},
        {'sections': []},
        {'sections': {'<b>Added</b>': ['Notes']}},
        {'sections': {'Added': ['<b>Notes</b>']}},
        {'sections': {'Added': ['Read https://example.com']}},
        {'sections': {'Added': ['[Notes](example.com)']}},
    ],
)
def test_rejects_invalid_manifest_entry(tmp_path, override):
    manifest = tmp_path / 'releases.json'
    entry = {'released_at': '2026-11-18', 'sections': {'Added': ['Notes']}}
    manifest.write_text(json.dumps({'1.0.0': entry | override}))
    with pytest.raises(ValueError):
        validate_release_build('1.0.0', manifest)


def test_rejects_mismatched_release():
    with pytest.raises(ValueError, match='missing'):
        validate_release_build('99.0.0')


def test_latest_release_version_reads_highest_semver(tmp_path):
    manifest = tmp_path / 'releases.json'
    entry = {'released_at': '2026-11-18', 'sections': {'Added': ['Notes']}}
    manifest.write_text(json.dumps({'0.1.0': entry, '0.10.0': entry, '0.2.0': entry}))
    assert latest_release_version(manifest) == '0.10.0'


def test_release_0_5_0_and_load_releases_order():
    validate_release_build('0.4.1')
    entry_041 = load_release('0.4.1')
    assert entry_041.released_at == date(2026, 11, 30)
    assert set(entry_041.sections) == {'Improved', 'Fixed'}

    validate_release_build('0.5.0')
    entry_050 = load_release('0.5.0')
    assert entry_050.released_at == date(2026, 12, 5)
    assert set(entry_050.sections) == {'Added', 'Improved', 'Fixed'}

    validate_release_build('0.5.1')
    entry_051 = load_release('0.5.1')
    assert entry_051.released_at == date(2026, 12, 5)
    assert set(entry_051.sections) == {'Fixed'}

    all_releases = load_releases()
    assert [item.version for item in all_releases] == [
        '0.5.1',
        '0.5.0',
        '0.4.1',
        '0.4.0',
        '0.3.1',
        '0.3.0',
        '0.2.1',
        '0.2.0',
        '0.1.1',
        '0.1.0',
    ]

    capped = load_releases(max_version='0.2.0')
    assert [item.version for item in capped] == ['0.2.0', '0.1.1', '0.1.0']

    repo_root = Path(__file__).resolve().parents[3]
    validate_workspace_version_alignment('0.5.1', repo_root)


def test_version_scheme_enforces_bugfix_and_section_rules(tmp_path):
    manifest = tmp_path / 'releases.json'

    # Valid bugfix release 0.5.1 (Fixed + optional Improved, no Added).
    manifest.write_text(
        json.dumps(
            {
                '0.5.1': {
                    'released_at': '2026-12-01',
                    'sections': {'Fixed': ['Fixed a sync issue.'], 'Improved': ['Faster startup.']},
                }
            }
        )
    )
    entry = load_release('0.5.1', manifest)
    assert entry.version == '0.5.1'

    # Bugfix release with Added must fail.
    manifest.write_text(
        json.dumps(
            {
                '0.5.1': {
                    'released_at': '2026-12-01',
                    'sections': {'Added': ['New feature.'], 'Fixed': ['Fixed a bug.']},
                }
            }
        )
    )
    with pytest.raises(ValueError, match="cannot include an 'Added' section"):
        validate_release_build('0.5.1', manifest)

    # Bugfix release without Fixed must fail.
    manifest.write_text(
        json.dumps({'0.5.1': {'released_at': '2026-12-01', 'sections': {'Improved': ['Tweaks.']}}})
    )
    with pytest.raises(ValueError, match="must include a 'Fixed' section"):
        validate_release_build('0.5.1', manifest)

    # Unknown section title must fail.
    manifest.write_text(
        json.dumps({'0.6.0': {'released_at': '2026-12-02', 'sections': {'Changed': ['Something.']}}})
    )
    with pytest.raises(ValueError, match='Added/Improved/Fixed'):
        validate_release_build('0.6.0', manifest)
