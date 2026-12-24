"""Fetch the real directory listings `bench/infer_layouts.py` measures.

    uv run python bench/layouts/fetch.py [NAME ...]

Each corpus is the list of file paths of one public dataset, bucket, model
repository or package: names only, no contents are kept. ``DEV`` was read while
the inference was designed. ``HELD_OUT`` was chosen and fetched before the
design, and only measured once it was fixed. ``CONFIRM`` was chosen and fetched
after that, to measure a later refinement on listings not seen before.

Listings change upstream, so the fetched ones are kept beside this script
(``dev/``, ``held_out/``, ``confirm/``) with their hashes in ``SHA256SUMS``; the
script documents where they come from. A listing longer than its limit is cut
there, so its last group may be partial.
"""

import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


HERE = Path(__file__).parent
S3 = "https://{}.s3.amazonaws.com/"


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "layout-listing"})  # noqa: S310
    with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310
        return r.read(), r.headers


def s3(bucket, prefix="", limit=6000, strip=0, base=None):
    """Keys of a public bucket under ``prefix``, without the first ``strip`` parts."""
    out, token = [], None
    while len(out) < limit:
        q = {"list-type": "2", "prefix": prefix, "max-keys": "1000"}
        if token:
            q["continuation-token"] = token
        body, _ = get((base or S3.format(bucket)) + "?" + urllib.parse.urlencode(q))
        root = ET.fromstring(body)  # noqa: S314 - a listing from the bucket's own endpoint
        ns = {"s": root.tag[1:].partition("}")[0]}
        out += [k.text for k in root.findall("s:Contents/s:Key", ns)]
        nxt = root.find("s:NextContinuationToken", ns)
        if nxt is None:
            break
        token = nxt.text
    return ["/".join(k.split("/")[strip:]) for k in out if not k.endswith("/")]


def many(*parts):
    return [p for ps in parts for p in ps]


def openneuro(ds, limit=6000):
    return s3("", f"{ds}/", limit, 1, "https://s3.amazonaws.com/openneuro.org")


def hf(kind, repo, limit=6000):
    url = f"https://huggingface.co/api/{kind}/{repo}/tree/main?recursive=true"
    out = []
    while url and len(out) < limit:
        body, headers = get(url)
        out += [e["path"] for e in json.loads(body) if e["type"] == "file"]
        m = re.search(r'<([^>]+)>; rel="next"', headers.get("Link") or "")
        url = m[1] if m else None
    return out


def archive(url, strip):
    body, _ = get(url)
    if url.endswith((".whl", ".zip")):
        names = [
            n for n in zipfile.ZipFile(io.BytesIO(body)).namelist() if n[-1] != "/"
        ]
    else:
        with tarfile.open(fileobj=io.BytesIO(body)) as t:
            names = [m.name for m in t if m.isfile() or m.issym()]
    return ["/".join(n.split("/")[strip:]) for n in names]


def pypi(name, version, kind):
    meta = json.loads(get(f"https://pypi.org/pypi/{name}/{version}/json")[0])
    files = [f for f in meta["urls"] if f["packagetype"] == kind]
    url = sorted(f["url"] for f in files)[0]
    return archive(url, 0 if kind == "bdist_wheel" else 1)


def npm(name, version):
    base = name.rpartition("/")[2]
    return archive(f"https://registry.npmjs.org/{name}/-/{base}-{version}.tgz", 1)


DEV = {
    "bids-multimodal": lambda: openneuro("ds000117"),
    "bids-small": lambda: openneuro("ds000001"),
    "hf-fineweb": lambda: hf("datasets", "HuggingFaceFW/fineweb"),
    "hf-sdxl": lambda: hf("models", "stabilityai/stable-diffusion-xl-base-1.0"),
    "goes16": lambda: many(
        *(
            s3("noaa-goes16", f"ABI-L2-{p}/2023/{d:03d}/", 700)
            for p in ("CMIPF", "ACMC", "MCMIPC")
            for d in (1, 200)
        )
    ),
    "wheel-scikit-learn": lambda: pypi("scikit-learn", "1.5.2", "bdist_wheel"),
    "npm-date-fns": lambda: npm("date-fns", "3.6.0"),
}

HELD_OUT = {
    "bids-eeg": lambda: openneuro("ds003104"),
    "bids-task-fmri": lambda: openneuro("ds000114"),
    "bids-sessions": lambda: openneuro("ds001499", 5000),
    "bids-ieeg": lambda: openneuro("ds003688", 5000),
    "physionet-ptbdb": lambda: s3("physionet-open", "ptbdb/1.0.0/", 3000, 2),
    "physionet-gait": lambda: s3(
        "physionet-open", "gait-maturation-db/1.0.0/", 3000, 2
    ),
    "genomes-1000": lambda: s3("1000genomes", "phase3/data/", 5000, 1),
    "sentinel-cogs": lambda: s3(
        "",
        "sentinel-s2-l2a-cogs/30/U/XC/",
        5000,
        0,
        "https://sentinel-cogs.s3.us-west-2.amazonaws.com/",
    ),
    "goes18-lightning": lambda: many(
        *(
            s3("noaa-goes18", f"{p}/2024/{d:03d}/", 900)
            for p in ("GLM-L2-LCFA", "ABI-L1b-RadM")
            for d in (10, 11)
        )
    ),
    "hf-c4": lambda: hf("datasets", "allenai/c4", 5000),
    "hf-wikipedia": lambda: hf("datasets", "wikimedia/wikipedia", 5000),
    "hf-glue": lambda: hf("datasets", "nyu-mll/glue"),
    "hf-sd15": lambda: hf("models", "stable-diffusion-v1-5/stable-diffusion-v1-5"),
    "wheel-django": lambda: pypi("Django", "5.1.4", "bdist_wheel"),
    "wheel-botocore": lambda: pypi("botocore", "1.35.80", "bdist_wheel"),
    "sdist-pandas": lambda: pypi("pandas", "2.2.3", "sdist"),
    "npm-mui-material": lambda: npm("@mui/material", "6.1.10"),
    "npm-typescript": lambda: npm("typescript", "5.7.2"),
}


CONFIRM = {
    "bids-parkinson-eeg": lambda: openneuro("ds002778"),
    "bids-mne-sample": lambda: openneuro("ds000248"),
    "bids-dwi": lambda: openneuro("ds001226", 5000),
    "hrrr-weather": lambda: s3("noaa-hrrr-bdp-pds", "hrrr.20230101/conus/", 5000),
    "gnomad-release": lambda: s3("gnomad-public-us-east-1", "release/", 5000),
    "hf-opus-100": lambda: hf("datasets", "Helsinki-NLP/opus-100", 5000),
    "hf-bge-m3": lambda: hf("models", "BAAI/bge-m3"),
    "wheel-ansible-core": lambda: pypi("ansible-core", "2.18.1", "bdist_wheel"),
    "sdist-matplotlib": lambda: pypi("matplotlib", "3.10.0", "sdist"),
    "npm-babel-runtime": lambda: npm("@babel/runtime", "7.26.0"),
    "npm-highlight": lambda: npm("highlight.js", "11.11.0"),
}


def main(argv):
    splits = {"dev": DEV, "held_out": HELD_OUT, "confirm": CONFIRM}
    for split, corpora in splits.items():
        for name, make in corpora.items():
            to = HERE / split / f"{name}.txt.gz"
            if (argv and name not in argv) or (not argv and to.exists()):
                continue
            try:
                paths = sorted(set(make()))
            except Exception as e:  # noqa: BLE001 - report it, fetch the others
                print(f"{split}/{name}: {e!r}")
                continue
            to.parent.mkdir(exist_ok=True)
            text = "\n".join(paths).encode() + b"\n"
            to.write_bytes(gzip.compress(text, 9, mtime=0))
            digest = hashlib.sha256(text).hexdigest()[:12]
            print(
                f"{split}/{name}: {len(paths)} paths, {to.stat().st_size} bytes, {digest}"
            )


if __name__ == "__main__":
    main(sys.argv[1:])
