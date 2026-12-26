"""Download and unpack the Starr claims pack into backend/data/ (git-ignored).

    python -m scripts.fetch_dataset
"""
import io
import sys
import zipfile
from pathlib import Path

import httpx

URL = "https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832538736-starr_claims_v1.zip"
DEST = Path(__file__).resolve().parents[1] / "data"


def main() -> None:
    if (DEST / "claims_index.json").exists():
        print(f"dataset already in {DEST}")
        return
    print(f"downloading {URL} ...")
    r = httpx.get(URL, timeout=300, follow_redirects=True)
    r.raise_for_status()
    DEST.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        for m in z.infolist():
            target = (DEST / m.filename).resolve()
            if DEST.resolve() not in target.parents and target != DEST.resolve():
                sys.exit(f"unsafe path in zip: {m.filename}")
        z.extractall(DEST)
    print(f"unpacked to {DEST}")


if __name__ == "__main__":
    main()
