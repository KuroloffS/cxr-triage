"""Download a slice of the NIH ChestX-ray14 dataset from its public Box share.

The full dataset is 12 archives (~45 GB). For the pipeline demo one archive
(images_001, ~2 GB, ~5k images) is plenty. Usage:

    python scripts/download_nih.py --archives 1 --out data/nih
"""
from __future__ import annotations

import argparse
import tarfile
import urllib.request
from pathlib import Path

BASE = "https://nihcc.app.box.com/index.php?rm=box_download_shared_file&vanity_name=ChestXray-NIHCC&file_id=f_{}"

FILES = {
    "Data_Entry_2017_v2020.csv": "219760887468",
    "BBox_List_2017.csv": "219760940956",
    "test_list.txt": "256055473534",
    "train_val_list.txt": "256056636701",
}

ARCHIVES = {
    1: "219764235225", 2: "219767703471", 3: "219770039352", 4: "221185642661",
    5: "219776556743", 6: "219777758783", 7: "220610700915", 8: "219776273384",
    9: "219782291318", 10: "219781375034", 11: "219777519815", 12: "219778785923",
}


def fetch(file_id: str, dest: Path) -> None:
    if dest.exists() and dest.stat().st_size > 0:
        print(f"skip {dest.name} (exists)")
        return
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"downloading {dest.name} ...", flush=True)
    with urllib.request.urlopen(BASE.format(file_id)) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length", 0))
        done = 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if total and done % (100 << 20) < (1 << 20):
                print(f"  {done / total:5.1%}", flush=True)
    tmp.rename(dest)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--archives", type=int, nargs="*", default=[1], help="archive numbers 1-12")
    ap.add_argument("--out", type=Path, default=Path("data/nih"))
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    for name, fid in FILES.items():
        fetch(fid, args.out / name)

    for n in args.archives:
        tgz = args.out / f"images_{n:03d}.tar.gz"
        fetch(ARCHIVES[n], tgz)
        print(f"extracting {tgz.name} ...", flush=True)
        with tarfile.open(tgz) as t:
            t.extractall(args.out, filter="data")  # -> data/nih/images/*.png
    print("done:", len(list((args.out / "images").glob("*.png"))), "images")


if __name__ == "__main__":
    main()
