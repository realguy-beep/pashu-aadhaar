"""Build muzzle_model.npz, the "is this a cattle nose?" check used by the quality gate.

    python fit_muzzle_model.py path/to/BeefCattle_Muzzle_database

It learns what muzzle photos look like (texture and colour) from the dataset alone; no
pictures of other things are needed. A photo far from that is refused as "not_muzzle".
Rerun it after adding your own field photos (one folder per animal) to cover Indian breeds.
"""
import argparse
import glob
import os
import random

import numpy as np

import pashu_core as pc


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("root")
    ap.add_argument("--per-cow", type=int, default=6)
    args = ap.parse_args()

    files = [f for c in sorted(os.listdir(args.root))
             for f in sorted(glob.glob(os.path.join(args.root, c, "*")))[:args.per_cow]]
    random.Random(1).shuffle(files)
    X = []
    for f in files:
        try:
            X.append(pc.muzzle_features(pc.load_image(f)))
        except ValueError:
            pass
    X = np.array(X)
    n = int(len(X) * 0.8)
    train, held = X[:n], X[n:]
    mu = train.mean(0)
    inv = np.linalg.inv(np.cov(train, rowvar=False) + np.eye(X.shape[1]) * 1e-4)

    def dist(x):
        d = x - mu
        return np.sqrt(np.einsum("ij,jk,ik->i", d, inv, d))

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "muzzle_model.npz")
    np.savez(out, mu=mu, inv=inv)
    dh = dist(held)
    print(f"{len(X)} photos. Held-out muzzle distance: median {np.median(dh):.1f}, "
          f"99th percentile {np.percentile(dh, 99):.1f}")
    print(f"Held-out muzzles refused at MAX_MUZZLE_DISTANCE={pc.MAX_MUZZLE_DISTANCE}: "
          f"{(dh > pc.MAX_MUZZLE_DISTANCE).mean() * 100:.1f}%")
    print("Saved", out)


if __name__ == "__main__":
    main()
