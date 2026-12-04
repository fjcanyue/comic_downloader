# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Install the comic CLI and one client's skill without a Git checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http import HTTPStatus
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

REPOSITORY = 'fjcanyue/comic_downloader'
API = f'https://api.github.com/repos/{REPOSITORY}'
RAW = f'https://raw.githubusercontent.com/{REPOSITORY}'
SKILL = '.agents/skills/comic-library/SKILL.md'
REQUIRED = {'main.py', 'pyproject.toml', 'uv.lock', SKILL}
FETCH_ATTEMPTS = 3


def runtime_file(name: str) -> bool:
    return name in REQUIRED or bool(
        re.fullmatch(r'downloader/(?:[\w-]+/)*[\w-]+\.py|configs/[\w.-]+\.json', name)
    )


def fetch(url: str) -> bytes:
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            with urlopen(url, timeout=30) as response:  # noqa: S310 - fixed HTTPS origins
                return response.read()
        except (URLError, TimeoutError) as exc:  # noqa: PERF203 - retry transient network failures
            if attempt == FETCH_ATTEMPTS or (
                isinstance(exc, HTTPError) and exc.code < HTTPStatus.INTERNAL_SERVER_ERROR
            ):
                raise
            time.sleep(attempt)
    raise AssertionError('unreachable')


def download_blob(staging: Path, revision: str, entry: dict) -> None:
    name = entry['path']
    data = fetch(f'{RAW}/{revision}/{name}')
    blob = b'blob %d\0' % len(data) + data
    if hashlib.sha1(blob, usedforsecurity=False).hexdigest() != entry['sha']:
        raise ValueError(f'文件校验失败：{name}')
    destination = staging / PurePosixPath(name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)


def install_sources(base: Path, revision: str) -> Path:
    target = base / revision
    if target.is_dir():
        return target
    tree = json.loads(fetch(f'{API}/git/trees/{revision}?recursive=1'))
    entries = [e for e in tree['tree'] if e['type'] == 'blob' and runtime_file(e['path'])]
    if tree['truncated'] or not REQUIRED.issubset(e['path'] for e in entries):
        raise ValueError('远端运行文件清单不完整。')
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as temp:
        staging = Path(temp) / 'runtime'
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(partial(download_blob, staging, revision), entries))
        try:
            staging.rename(target)
        except OSError:
            # A concurrent installer may already have published the same verified files.
            if not target.is_dir():
                raise
    return target


def install(client: str, home: Path) -> dict:
    uv = shutil.which('uv')
    if not uv:
        raise RuntimeError(
            '需要 uv，请先安装 https://docs.astral.sh/uv/getting-started/installation/'
        )
    revision = json.loads(fetch(f'{API}/commits/main'))['sha']
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('远端版本号无效。')
    runtime = install_sources(home / '.comic-downloader' / 'versions', revision)
    env = os.environ.copy()
    env['UV_PROJECT_ENVIRONMENT'] = str(runtime / '.venv')
    subprocess.run(  # noqa: S603 - executable found on PATH, no shell
        [uv, 'sync', '--project', str(runtime), '--frozen', '--no-dev', '--no-install-project'],
        env=env,
        check=True,
    )
    python = runtime / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    command = [str(python), str(runtime / 'main.py'), 'agent']
    subprocess.run([*command, '--help'], stdout=subprocess.DEVNULL, check=True)  # noqa: S603
    client_dir = '.claude' if client == 'claude' else '.agents'
    skill = home / client_dir / 'skills' / 'comic-library' / 'SKILL.md'
    skill.parent.mkdir(parents=True, exist_ok=True)
    argv = json.dumps(command, ensure_ascii=False)
    content = (runtime / SKILL).read_text(encoding='utf-8')
    content += f'\n## 本机启动参数\n\n调用下载器时使用以下参数数组，然后追加操作名和参数。\n\n```json\n{argv}\n```\n'
    with tempfile.NamedTemporaryFile(dir=skill.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(content.encode('utf-8'))
    try:
        temp.replace(skill)
    finally:
        temp.unlink(missing_ok=True)
    return {'revision': revision, 'skill': str(skill), 'command': command}


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--client', choices=('claude', 'codex', 'opencode', 'goose'), required=True)
    args = cli.parse_args()
    try:
        result = install(args.client, Path.home())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        cli.exit(1, f'安装失败：{exc}\n')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
