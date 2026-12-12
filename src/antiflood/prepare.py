"""Install the pinned MapLibre browser assets."""
from base64 import b64encode
from hashlib import sha512
from io import BytesIO
from pathlib import Path
from shutil import copyfileobj
from tarfile import open as open_tar
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
from .data import ROOT

MAPLIBRE_VERSION = "6.19.0"
MAPLIBRE_INTEGRITY = "3bOrnfddggUYudLGJFsYFvqulUyvSxy4iQzd/uURI7ZhgYEZifdSrECujRSghaCpc+v/ZsFI0Y6ZsGSilEtE+w=="


def save_if_missing(path: Path, source, validate=None):
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Preparing {path}", flush=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
        try:
            with source() as response:
                copyfileobj(response, tmp)
            tmp.close()
            if validate:
                validate(temporary)
            temporary.replace(path)
        finally:
            tmp.close()
            temporary.unlink(missing_ok=True)
    print(f"Prepared {path}", flush=True)


def prepare_maplibre():
    directory = ROOT / "web/vendor"
    assets = (
        "dist/maplibre-gl.mjs", "dist/maplibre-gl-shared.mjs",
        "dist/maplibre-gl-worker.mjs", "dist/maplibre-gl.css", "LICENSE.txt",
    )
    if all((directory / Path(name).name).is_file() for name in assets):
        return
    url = f"https://registry.npmjs.org/maplibre-gl/-/maplibre-gl-{MAPLIBRE_VERSION}.tgz"
    with urlopen(url, timeout=60) as response:
        package = response.read()
    if b64encode(sha512(package).digest()).decode() != MAPLIBRE_INTEGRITY:
        raise ValueError("MapLibre package checksum did not match.")
    with open_tar(fileobj=BytesIO(package), mode="r:gz") as archive:
        for name in assets:
            save_if_missing(directory / Path(name).name, lambda: archive.extractfile(f"package/{name}"))
