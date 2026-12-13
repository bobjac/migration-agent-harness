"""Content-addressed evidence bundles. Azure imports are lazy."""
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import zipfile


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def bundle(files):
    """Explicit map of archive names to reviewed file paths; never recurse implicitly."""
    buf = io.BytesIO()
    manifest = {}
    total = 0
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        for name, path in sorted(files.items()):
            p = PurePosixPath(name)
            if (p.is_absolute() or '..' in p.parts or '\\' in name or ':' in name
                    or name == 'manifest.json' or any(part.startswith('.') for part in p.parts)):
                raise ValueError('Unsafe evidence name')
            path = Path(path)
            if path.is_symlink() or not path.is_file() or any(x.is_symlink() for x in path.parents):
                raise ValueError('Expected regular evidence file')
            if hasattr(path, 'is_junction') and any(x.is_junction() for x in (path,*path.parents)):
                raise ValueError('Junction in evidence path')
            total += path.stat().st_size
            if total > 64_000_000:
                raise ValueError('Evidence bundle too large')
            raw = path.read_bytes()
            manifest[name] = {'sha256': digest(raw), 'bytes': len(raw)}
            info = zipfile.ZipInfo(name, (1980,1,1,0,0,0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, raw)
        info = zipfile.ZipInfo('manifest.json', (1980,1,1,0,0,0))
        info.compress_type = zipfile.ZIP_DEFLATED
        z.writestr(info, json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode())
    return buf.getvalue(), manifest


def verify_bundle(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        names = z.namelist()
        manifest = json.loads(z.read('manifest.json'))
        if len(names) != len(set(names)) or set(names) != set(manifest) | {'manifest.json'}:
            raise ValueError('Bundle contents mismatch')
        for name, info in manifest.items():
            data = z.read(name)
            if digest(data) != info['sha256'] or len(data) != info['bytes']:
                raise ValueError('Bundle digest mismatch')
    return manifest


def publish(container, raw, prefix):
    """Create-only upload, then download and verify. Existing identical blob is reusable."""
    from azure.core.exceptions import ResourceExistsError
    verify_bundle(raw)
    checksum = digest(raw)
    blob = container.get_blob_client(f'{prefix}/{checksum}.zip')
    try:
        blob.upload_blob(raw, overwrite=False, metadata={'sha256': checksum})
    except ResourceExistsError:
        pass
    received = blob.download_blob().readall()
    if digest(received) != checksum:
        raise ValueError('Blob integrity mismatch')
    verify_bundle(received)
    return {'name': blob.blob_name, 'sha256': checksum, 'bytes': len(raw), 'verified': True}
