"""Download the three TLC files the demo uses (4 MB), checked by digest."""

import hashlib
import urllib.request
from pathlib import Path


URL = "https://d37ci6vzurychx.cloudfront.net/trip-data/"
MONTHS = [(2024, 1), (2024, 2), (2024, 3)]
SHA256 = {
    "green_tripdata_2024-01.parquet": "1512a953bed564ac68dcb622827424dfb4f68ad93c2a4572e50ef6ab0b09c1ad",
    "green_tripdata_2024-02.parquet": "cb7eb405ee7e795c9fd6b8ad1b291f46f4e0a1cd60a57067b0aaca2420e8bc5d",
    "green_tripdata_2024-03.parquet": "43dedd66dd556acfc38da679a174b6adc32e01dd6dccad14bdfdf1521a14abed",
}


def fetch(cache: Path) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    for name, want in SHA256.items():
        path = cache / name
        if not path.exists():
            urllib.request.urlretrieve(URL + name, path)
        got = hashlib.sha256(path.read_bytes()).hexdigest()
        if got != want:
            raise SystemExit(
                f"{path} has digest {got}, not {want}: TLC may have reissued it"
            )
    return cache


if __name__ == "__main__":
    print(fetch(Path("data")))
