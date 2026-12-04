import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from scripts import install_chat

REVISION = 'a' * 40


def test_install_fetches_only_runtime_blobs_and_reuses_complete_cache(tmp_path, monkeypatch):
    runtime = install_chat.REQUIRED | {'downloader/sources/registry.py', 'configs/morui.json'}
    all_paths = runtime | {'docs/demo.gif', 'tests/test_sources.py', 'downloader/../../escape.py'}
    data = b'fixture'
    digest = hashlib.sha1(b'blob 7\0fixture', usedforsecurity=False).hexdigest()
    entries = [dict(type='blob', path=name, sha=digest) for name in sorted(all_paths)]
    calls = []

    def fetch(url):
        if url.startswith(install_chat.API):
            return json.dumps({'tree': entries, 'truncated': False}).encode()
        name = url.removeprefix(f'{install_chat.RAW}/{REVISION}/')
        calls.append(name)
        return data

    monkeypatch.setattr(install_chat, 'fetch', fetch)
    base = tmp_path / 'versions'
    entries[0]['sha'] = 'bad digest'  # the first path is the required skill file
    with pytest.raises(ValueError, match='校验失败'):
        install_chat.install_sources(base, REVISION)
    assert not (base / REVISION).exists()
    entries[0]['sha'] = digest
    calls.clear()
    target = install_chat.install_sources(base, REVISION)
    assert set(calls) == runtime
    assert {(p.relative_to(target)).as_posix() for p in target.rglob('*') if p.is_file()} == runtime
    calls.clear()
    assert install_chat.install_sources(base, REVISION) == target
    assert not calls


@pytest.mark.parametrize(
    ('client', 'folder'),
    [
        ('claude', '.claude'),
        ('codex', '.agents'),
        ('opencode', '.agents'),
        ('goose', '.agents'),
    ],
)
def test_installed_skill_contains_working_directory_independent_command(
    tmp_path, monkeypatch, client, folder
):
    home = tmp_path / 'user with spaces'
    runtime = home / '.comic-downloader' / 'versions' / REVISION
    source_skill = runtime / install_chat.SKILL
    source_skill.parent.mkdir(parents=True)
    source_skill.write_text('skill body', encoding='utf-8')
    monkeypatch.setattr(install_chat, 'fetch', lambda _: json.dumps({'sha': REVISION}).encode())
    monkeypatch.setattr(install_chat, 'install_sources', lambda *_: runtime)
    monkeypatch.setattr(install_chat.shutil, 'which', lambda _: '/tools/uv')
    commands = []
    monkeypatch.setattr(
        install_chat.subprocess, 'run', lambda args, **kwargs: commands.append(args)
    )
    result = install_chat.install(client, home)
    skill = home / folder / 'skills' / 'comic-library' / 'SKILL.md'
    content = skill.read_text(encoding='utf-8')
    assert result['skill'] == str(skill)
    assert json.dumps(result['command'], ensure_ascii=False) in content
    assert commands[-1] == [*result['command'], '--help']
    assert Path(result['command'][0]).is_absolute()
    assert Path(result['command'][1]) == runtime / 'main.py'
    assert '--no-dev' in commands[0]

    def failed_sync(*args, **kwargs):
        raise subprocess.CalledProcessError(1, 'uv')

    monkeypatch.setattr(install_chat.subprocess, 'run', failed_sync)
    with pytest.raises(subprocess.CalledProcessError):
        install_chat.install(client, home)
    assert skill.read_text(encoding='utf-8') == content
