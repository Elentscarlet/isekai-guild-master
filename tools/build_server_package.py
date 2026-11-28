"""Build the server for the current platform, or package a source ZIP / Linux tarball."""
import argparse
import hashlib
from importlib.util import find_spec
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from build_update_release import ROOT, SERVER, VERSION, package


def build_executable(target, onedir=False):
    name = target.name if onedir else target.stem
    with tempfile.TemporaryDirectory(prefix='server-build-', dir=target.parent) as directory:
        staging = Path(directory)
        args = [
            sys.executable, '-B', '-m', 'PyInstaller', '--noconfirm',
            '--onedir' if onedir else '--onefile', '--console', '--noupx',
            '--name', name, '--distpath', str(staging),
            '--workpath', str(staging / 'work'), '--specpath', str(staging),
        ]
        for resource in ('guild_content.json', 'guild_asset_manifest.json', 'guild_card_layouts.json',
                         'site', 'replay_web', 'card_components', 'images'):
            path = SERVER / resource
            if path.exists():
                destination = resource if path.is_dir() else '.'
                args.extend(['--add-data', f'{path}:{destination}'])
        env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(staging / 'cache'))
        subprocess.run([*args, str(SERVER / 'server.py')], env=env, check=True)
        if onedir:
            output = staging / name
            executable = output / (name + ('.exe' if sys.platform == 'win32' else ''))
            subprocess.run([str(executable), '--help'], cwd=output, stdout=subprocess.DEVNULL, check=True)
            digest = hashlib.sha256(executable.read_bytes()).hexdigest()
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
            output.replace(target)
        else:
            output = staging / (name + ('.exe' if sys.platform == 'win32' else ''))
            subprocess.run([str(output), '--help'], cwd=staging, stdout=subprocess.DEVNULL, check=True)
            digest = hashlib.sha256(output.read_bytes()).hexdigest()
            output.replace(target)
    return digest


def build_linux_tar(target):
    """Package a directly runnable Linux tree; requires python3 (3.9+) on the host."""
    archive_root = 'guild-server'
    skipped_parts = {'__pycache__', '.idea', '.git', '.venv', 'replays', 'downloads',
                     'replay-cache', 'tools', 'build', 'dist', '.pytest_cache', '.mypy_cache'}
    skipped_names = {'server_config.json', 'BUILD_INFO.json'}
    with tarfile.open(target, 'w:gz', compresslevel=6) as archive:
        for path in sorted(SERVER.rglob('*')):
            relative = path.relative_to(SERVER)
            if any(part in skipped_parts for part in relative.parts):
                continue
            if path.name in skipped_names or path.suffix in ('.pyc', '.pyo'):
                continue
            info = archive.gettarinfo(str(path), f'{archive_root}/{relative.as_posix()}')
            info.uid = info.gid = 0
            info.uname = info.gname = ''
            if path.is_dir():
                info.mode = 0o755
            elif path.name == 'start.sh':
                info.mode = 0o755
            else:
                info.mode = 0o644
            if path.is_file():
                with path.open('rb') as handle:
                    archive.addfile(info, handle)
            else:
                archive.addfile(info)
    return hashlib.sha256(target.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-zip', action='store_true', help='package the Python sources for Linux or Windows')
    parser.add_argument('--linux-tar', action='store_true',
                        help='package a Linux tarball with start.sh (Python 3.9+ required on the host)')
    parser.add_argument('--onedir', action='store_true',
                        help='build a runnable folder (executable + _internal) instead of a single-file executable')
    parser.add_argument('--output', type=Path, help='override the output path')
    args = parser.parse_args()
    if sum((args.source_zip, args.linux_tar, args.onedir)) > 1:
        parser.error('--source-zip, --linux-tar and --onedir cannot be combined')
    if not (SERVER / 'server.py').is_file():
        parser.error(f'Server entry point not found: {SERVER / "server.py"}')
    if args.source_zip:
        filename = f'guild-server-{VERSION}.zip'
        target = (args.output or ROOT / 'dist' / filename).resolve()
        suffix = '.zip'
    elif args.linux_tar:
        filename = f'guild-server-linux-{VERSION}.tar.gz'
        target = (args.output or ROOT / 'dist' / filename).resolve()
        suffix = '.tar.gz'
    elif args.onedir:
        target = (args.output or ROOT / 'dist' / 'GuildMasterServer').resolve()
        if target.suffix.lower() == '.exe':
            target = target.with_suffix('')
        suffix = ''
    else:
        filename = 'GuildMasterServer.exe' if sys.platform == 'win32' else 'GuildMasterServer'
        target = (args.output or ROOT / 'dist' / filename).resolve()
        suffix = '.exe' if sys.platform == 'win32' else ''
    if target.is_relative_to(SERVER) or (suffix and not target.name.lower().endswith(suffix)):
        parser.error(f'--output must be a {suffix or "directory"} path outside the server source directory')
    if not args.source_zip and not args.linux_tar:
        if find_spec('PyInstaller') is None:
            parser.error('Install PyInstaller with python -m pip install pyinstaller.')

    target.parent.mkdir(parents=True, exist_ok=True)
    if args.source_zip:
        artifact = package(SERVER, target,
                           exclude={'server_config.json', '.idea', '.venv', '.git', '.env'},
                           refresh_manifest=True)
        digest = artifact['sha256']
    elif args.linux_tar:
        if not (SERVER / 'start.sh').is_file():
            parser.error('Linux launcher not found: guild-server/start.sh')
        digest = build_linux_tar(target)
    else:
        digest = build_executable(target, onedir=args.onedir)
    print(target)
    print(f'SHA-256 {digest}')


if __name__ == '__main__':
    main()
