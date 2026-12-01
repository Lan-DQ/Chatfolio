"""Build a GitHub release delta from two already validated Windows bundles."""
from argparse import ArgumentParser
from hashlib import file_digest
import json
from pathlib import Path
import shutil
from zipfile import ZIP_DEFLATED, ZipFile

from chatfolio_update_tool import delta_name
from workspace_updates import version_number


def packaged_version(path):
    return path.name.removeprefix('Chatfolio-').removesuffix('-win64.zip')


def package_entries(archive):
    return {entry.filename.removeprefix('Chatfolio/'): entry for entry in archive.infolist()
            if not entry.is_dir() and entry.filename.startswith('Chatfolio/')}


def build_delta(base, target, destination):
    previous, current = packaged_version(base), packaged_version(target)
    if version_number(previous) >= version_number(current):
        raise ValueError('The target bundle must be newer than the base bundle.')
    output = destination / delta_name(current, previous)
    pending = output.with_suffix('.pending')
    manifest = {'from': previous, 'to': current, 'files': []}
    with ZipFile(base) as old, ZipFile(target) as new, ZipFile(pending, 'w', ZIP_DEFLATED) as delta:
        before, after = package_entries(old), package_entries(new)
        if {name.split('/')[0] for name in before} - {name.split('/')[0] for name in after}:
            raise ValueError('Use a full update for a release that removes a program directory.')
        for name, entry in sorted(after.items()):
            with new.open(entry) as source:
                digest = file_digest(source, 'sha256').hexdigest()
            manifest['files'].append((name, entry.file_size, digest))
            prior = before.get(name)
            if prior and prior.file_size == entry.file_size and prior.CRC == entry.CRC:
                with old.open(prior) as source:
                    if file_digest(source, 'sha256').hexdigest() == digest:
                        continue
            with new.open(entry) as source, delta.open(entry.filename, 'w') as dest:
                shutil.copyfileobj(source, dest)
        delta.writestr('chatfolio-delta.json', json.dumps(manifest, separators=(',', ':')))
    pending.replace(output)
    return output


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('target', type=Path)
    parser.add_argument('--output-dir', type=Path, default=Path.cwd())
    args = parser.parse_args()
    print(build_delta(args.base, args.target, args.output_dir))
