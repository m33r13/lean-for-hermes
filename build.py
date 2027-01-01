"""Build a local Lean plugin archive with only the files Hermes needs."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
FILES = ('__init__.py', 'plugin.yaml', 'authority.py', 'selection.py', 'desktop/plugin.js', 'LICENSE')


def package():
    output = BytesIO()
    with ZipFile(output, 'w') as archive:
        for name in FILES:
            path = ROOT / name
            if path.resolve() != path or not path.is_file():
                raise ValueError(f'Expected a regular file: {name}')
            member = ZipInfo('lean/' + name)
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, path.read_bytes())
    return output.getvalue()


if __name__ == '__main__':
    data = package()
    target = ROOT / 'lean.zip'
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_file() or target.read_bytes() != data:
            raise SystemExit('Move the existing lean.zip aside before building.')
    else:
        with target.open('xb') as stream:
            stream.write(data)
    print(sha256(data).hexdigest(), ' lean.zip')
