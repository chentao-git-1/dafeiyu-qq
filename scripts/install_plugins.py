"""Copy the core and AstrBot adapters to a fresh, separate runtime directory."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


REPOSITORY = Path(__file__).resolve().parents[1]
TEXT_SUFFIXES = {'.py', '.yaml', '.yml', '.json', '.md', '.txt', '.toml', '.ini',
                 '.html', '.css', '.js', '.mjs', '.ts', '.svg'}
IGNORE = shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo', '.git', '.cache')


def render_tree(root, identities):
    if not identities:
        return
    pattern = re.compile('|'.join(re.escape(key) for key in sorted(identities, key=len, reverse=True)))
    for path in root.rglob('*'):
        if not path.is_file() or (path.suffix and path.suffix.lower() not in TEXT_SUFFIXES):
            continue
        try:
            original = path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue
        # Replace once: a rendered identity may equal a different example identifier.
        rendered = pattern.sub(lambda match: identities[match.group()], original)
        if rendered != original:
            path.write_text(rendered, encoding='utf-8')


def installation_plan(target, core_target=None, repository=REPOSITORY):
    repository = Path(repository).resolve()
    target = Path(target).expanduser().resolve()
    if core_target is None:
        if target.name != 'plugins' or target.parent.name != 'data':
            raise ValueError('Use <AstrBot>/data/plugins, or set --core-target <import-root>/dafeiyu')
        core_target = target.parent.parent / 'dafeiyu'
    core_target = Path(core_target).expanduser().resolve()
    if core_target.name != 'dafeiyu':
        raise ValueError('--core-target must name the dafeiyu package directory')
    for destination in (target, core_target):
        if (destination == repository or repository in destination.parents
                or destination in repository.parents):
            raise ValueError('Use an installation directory outside the source repository')
    if target == core_target or target in core_target.parents or core_target in target.parents:
        raise ValueError('Core must be outside the AstrBot plugin discovery directory')
    plan = [(repository / 'src/dafeiyu', core_target)]
    plan += [(source, target / source.name) for source in sorted((repository / 'plugins').iterdir())
             if source.is_dir() and not source.name.startswith('.') and source.name != '__pycache__']
    for source, destination in plan:
        if not source.is_dir():
            raise ValueError(f'Missing source directory: {source.name}')
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f'Target already exists; review an upgrade separately: {destination}')
    return plan


def source_revision(repository):
    try:
        def git(*args):
            return subprocess.check_output(["git","-C",str(repository),*args],
                                           stderr=subprocess.DEVNULL,text=True,timeout=3).strip()
        if Path(git("rev-parse","--show-toplevel")).resolve() == Path(repository).resolve():
            sha = git("rev-parse","HEAD")
            if re.fullmatch(r"[0-9a-f]{40}",sha):
                return sha + ("-dirty" if git("status","--porcelain","--","plugins","src","scripts/install_plugins.py") else "")
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


DEFAULT_PLATFORM_ID = 'dafeiyu-qq'
PLATFORM_ID_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{1,63}')


def install(target, identities, core_target=None, repository=REPOSITORY, platform_id=DEFAULT_PLATFORM_ID):
    if (not isinstance(identities, dict)
            or not all(str(key).isdigit() and str(value).isdigit() for key, value in identities.items())):
        raise ValueError('Identity mapping must contain numeric identifiers only')
    if not isinstance(platform_id, str) or not PLATFORM_ID_RE.fullmatch(platform_id):
        raise ValueError('platform_id must be 2-64 ASCII letters, digits, underscores, or hyphens')
    replacements = {str(key): str(value) for key, value in identities.items()}
    if platform_id != DEFAULT_PLATFORM_ID:
        replacements[DEFAULT_PLATFORM_ID] = platform_id
    plan = installation_plan(target, core_target, repository)
    # Render everything before publishing destinations. Never read runtime databases.
    with tempfile.TemporaryDirectory(prefix='dafeiyu-install-') as temporary:
        staged = Path(temporary)
        for index, (source, _) in enumerate(plan):
            prepared = staged / str(index)
            shutil.copytree(source, prepared, ignore=IGNORE)
            render_tree(prepared, replacements)
            if index == 0:
                (prepared / "source-revision").write_text(source_revision(repository) + "\n", encoding="ascii")
        for index, (_, destination) in enumerate(plan):
            # Refuse existing paths, including changes since preflight.
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(staged / str(index), destination)
    return [destination for _, destination in plan]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', required=True, help='<AstrBot>/data/plugins')
    parser.add_argument('--identities', required=True, help='Private JSON identity mapping')
    parser.add_argument('--core-target', help='Optional <Python import root>/dafeiyu directory')
    parser.add_argument('--platform-id', default=DEFAULT_PLATFORM_ID,
                        help='AstrBot OneBot platform ID to render (default: dafeiyu-qq)')
    args = parser.parse_args()
    try:
        identities = json.loads(Path(args.identities).read_text(encoding='utf-8'))
        destinations = install(args.target, identities, args.core_target, platform_id=args.platform_id)
    except (OSError, ValueError) as error:
        parser.exit(1, f'Installation stopped: {error}\n')
    print(f'Copied core and {len(destinations) - 1} plugins. Core: {destinations[0]}')
    print('Run AstrBot from its runtime root. Configure credentials and QQ permissions before enabling.')


if __name__ == '__main__':
    main()
