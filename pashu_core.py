import json
import os
import re
import shutil
import threading
import time
import uuid

import cv2
import numpy as np

IMG_SIZE = 300
MAX_FEATURES = 1200
RATIO = 0.75
DEFAULT_THRESHOLD = 15
MAX_PIXELS = 40_000_000
# Same-nose matches on the public dataset scale 0.82-1.24; this leaves room for cropping
# differences while refusing squashed fits between different animals.
MIN_SCALE, MAX_SCALE = 0.75, 1.33
# Matched points must cover this share of the photo. Real nose matches cover 13-100%
# (median 82%); a watermark or text shared by two photos of different cows covers under 6%.
MIN_SPREAD = 0.10
# "Does this look like a cattle nose?" A one-class model of muzzle texture and colour, fitted
# by fit_muzzle_model.py on the public muzzle dataset. Distance above this = not a muzzle.
MUZZLE_MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "muzzle_model.npz")
MAX_MUZZLE_DISTANCE = 8.0
COW_ID = re.compile(r"^PA-[0-9A-F]{8}$")

_sift = cv2.SIFT_create(nfeatures=MAX_FEATURES)
_clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
_flann = cv2.FlannBasedMatcher(dict(algorithm=1, trees=5), dict(checks=50))


def load_image(path_or_bytes):
    if isinstance(path_or_bytes, (bytes, bytearray)):
        arr = np.frombuffer(path_or_bytes, np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    else:
        img = cv2.imread(str(path_or_bytes), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Could not read image")
    if img.shape[0] * img.shape[1] > MAX_PIXELS:
        raise ValueError("Image is too large")
    return img


def preprocess(img):
    h, w = img.shape[:2]
    s = min(h, w)
    y0, x0 = (h - s) // 2, (w - s) // 2
    img = img[y0:y0 + s, x0:x0 + s]
    img = cv2.resize(img, (IMG_SIZE, IMG_SIZE), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    return _clahe.apply(gray)


def extract(img):
    gray = preprocess(img)
    kps, des = _sift.detectAndCompute(gray, None)
    if des is None or len(kps) < 5:
        return np.zeros((0, 2), np.float32), np.zeros((0, 128), np.float32), gray
    pts = np.array([k.pt for k in kps], np.float32)
    return pts, des.astype(np.float32), gray


def match(feat_a, feat_b, return_pairs=False):
    pa, da = feat_a
    pb, db = feat_b
    if len(da) < 5 or len(db) < 5:
        return (0, []) if return_pairs else 0
    knn = _flann.knnMatch(da, db, k=2)
    good = [p[0] for p in knn if len(p) == 2 and p[0].distance < RATIO * p[1].distance]
    # One-to-one: many query points pointing at the same gallery point is not evidence of a
    # match (flat or repetitive images do this), so keep only the best match per gallery point.
    best = {}
    for m in good:
        if m.trainIdx not in best or m.distance < best[m.trainIdx].distance:
            best[m.trainIdx] = m
    good = list(best.values())
    if len(good) < 6:
        return (0, []) if return_pairs else 0
    src = pa[[m.queryIdx for m in good]]
    dst = pb[[m.trainIdx for m in good]]
    M, mask = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC,
                                          ransacReprojThreshold=6.0,
                                          maxIters=2000, confidence=0.99)
    if mask is None or M is None:
        return (0, []) if return_pairs else 0
    # Two crops of the same nose differ by a modest zoom. A transform that shrinks everything
    # to a point (scale near 0) or blows it up is a degenerate fit, not a match.
    scale = float(np.hypot(M[0, 0], M[1, 0]))
    if not MIN_SCALE <= scale <= MAX_SCALE:
        return (0, []) if return_pairs else 0
    mask = mask.ravel().astype(bool)
    inliers = int(mask.sum())
    if inliers >= 3 and cv2.contourArea(cv2.convexHull(src[mask])) < MIN_SPREAD * IMG_SIZE ** 2:
        return (0, []) if return_pairs else 0
    if return_pairs:
        pairs = [(tuple(src[i]), tuple(dst[i])) for i in np.where(mask)[0]]
        return inliers, pairs
    return inliers


def draw_match(gray_a, gray_b, pairs, max_lines=60):
    a = cv2.cvtColor(gray_a, cv2.COLOR_GRAY2BGR)
    b = cv2.cvtColor(gray_b, cv2.COLOR_GRAY2BGR)
    gap = np.full((IMG_SIZE, 12, 3), 255, np.uint8)
    canvas = np.hstack([a, gap, b])
    off = IMG_SIZE + 12
    rng = np.random.default_rng(0)
    sel = pairs if len(pairs) <= max_lines else [pairs[i] for i in
                                                 rng.choice(len(pairs), max_lines, replace=False)]
    for (x1, y1), (x2, y2) in sel:
        p1 = (int(x1), int(y1))
        p2 = (int(x2) + off, int(y2))
        cv2.line(canvas, p1, p2, (60, 200, 60), 1, cv2.LINE_AA)
        cv2.circle(canvas, p1, 3, (0, 140, 255), -1)
        cv2.circle(canvas, p2, 3, (0, 140, 255), -1)
    return canvas


def confidence(inliers, threshold=DEFAULT_THRESHOLD):
    x = (inliers - threshold) / max(threshold, 1)
    return float(round(100 / (1 + np.exp(-3 * x)), 1))


class GalleryIndex:
    def __init__(self, shortlist=8):
        self.shortlist = shortlist
        self.items = []
        self._index = None

    def add(self, label, img_i, feat):
        if len(feat[1]) >= 5:
            self.items.append((label, img_i, feat))
            self._index = None

    def _build(self):
        des = [f[1] for _, _, f in self.items]
        self._owner = np.concatenate([np.full(len(d), k, np.int32)
                                      for k, d in enumerate(des)])
        self._labels = [l for l, _, _ in self.items]
        self._index = cv2.FlannBasedMatcher(dict(algorithm=1, trees=4), dict(checks=64))
        self._index.add([np.concatenate(des)])
        self._index.train()

    def search(self, q):
        if not self.items or len(q[1]) < 5:
            return []
        if self._index is None:
            self._build()
        knn = self._index.knnMatch(q[1], k=6)
        votes = np.zeros(len(self.items))
        for nbrs in knn:
            if not nbrs:
                continue
            first = nbrs[0]
            own = self._owner[first.trainIdx]
            lab = self._labels[own]
            other = next((n for n in nbrs[1:]
                          if self._labels[self._owner[n.trainIdx]] != lab), None)
            if other is None or first.distance < RATIO * other.distance:
                votes[own] += 1
        cand = np.argsort(-votes)[:self.shortlist]
        out = []
        for k in cand:
            if votes[k] == 0:
                break
            label, img_i, feat = self.items[k]
            out.append((match(q, feat), label, img_i))
        best = {}
        for s, label, img_i in out:
            if label not in best or s > best[label][0]:
                best[label] = (s, label, img_i)
        return sorted(best.values(), key=lambda x: -x[0])


MIN_KEYPOINTS = 40
MIN_SHARPNESS = 8.0
MIN_BRIGHT, MAX_BRIGHT = 35, 225


def _lbp_hist(g, r):
    g = g.astype(np.int16)
    h, w = g.shape
    c = g[r:h - r, r:w - r]
    code = np.zeros(c.shape, np.uint8)
    for k, (dy, dx) in enumerate([(-r, -r), (-r, 0), (-r, r), (0, r),
                                  (r, r), (r, 0), (r, -r), (0, -r)]):
        code |= (g[r + dy:h - r + dy, r + dx:w - r + dx] >= c).astype(np.uint8) << k
    bits = np.unpackbits(code[..., None], axis=-1)
    trans = np.abs(np.diff(np.concatenate([bits, bits[..., :1]], -1).astype(np.int8),
                           axis=-1)).sum(-1)
    lab = np.where(trans <= 2, bits.sum(-1), 9)
    return np.bincount(lab.ravel(), minlength=10) / lab.size


def muzzle_features(img):
    """Texture (LBP at 3 radii, edge directions, evenness) and colour of the centre square."""
    h, w = img.shape[:2]
    s = min(h, w)
    sq = img[(h - s) // 2:(h - s) // 2 + s, (w - s) // 2:(w - s) // 2 + s]
    sq = cv2.resize(sq, (160, 160), interpolation=cv2.INTER_AREA)
    if sq.ndim == 2:
        sq = cv2.cvtColor(sq, cv2.COLOR_GRAY2BGR)
    g = _clahe.apply(cv2.cvtColor(sq, cv2.COLOR_BGR2GRAY))
    sat = cv2.cvtColor(sq, cv2.COLOR_BGR2HSV)[..., 1].astype(float) / 255
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1)
    mag, ang = cv2.cartToPolar(gx, gy)
    hist = np.bincount(((ang % np.pi) / np.pi * 8).astype(int).ravel() % 8,
                       weights=mag.ravel(), minlength=8)
    hist = hist / (hist.sum() + 1e-9)
    tiles = np.array([mag[i:i + 40, j:j + 40].mean() for i in range(0, 160, 40)
                      for j in range(0, 160, 40)])
    parts = [_lbp_hist(g, 1), _lbp_hist(g, 2), _lbp_hist(g, 4),
             [sat.mean(), sat.std(), np.percentile(sat, 90)],
             [-(hist * np.log(hist + 1e-9)).sum(), hist.max()],
             [np.log1p(tiles.mean()), tiles.std() / (tiles.mean() + 1e-6)]]
    return np.concatenate([np.ravel(p) for p in parts]).astype(np.float64)


_muzzle = None


def muzzle_distance(img):
    """How far the photo is from a typical cattle nose (about 7 or less for real muzzles)."""
    global _muzzle
    if _muzzle is None:
        if not os.path.isfile(MUZZLE_MODEL):
            return 0.0
        z = np.load(MUZZLE_MODEL, allow_pickle=False)
        _muzzle = (z["mu"], z["inv"])
    mu, inv = _muzzle
    x = muzzle_features(img) - mu
    return float(np.sqrt(max(x @ inv @ x, 0.0)))


def check_quality(img, n_keypoints):
    h, w = img.shape[:2]
    s = min(h, w)
    g = img[(h - s) // 2:(h - s) // 2 + s, (w - s) // 2:(w - s) // 2 + s]
    g = cv2.resize(g, (IMG_SIZE, IMG_SIZE), interpolation=cv2.INTER_AREA)
    g = cv2.cvtColor(g, cv2.COLOR_BGR2GRAY) if g.ndim == 3 else g
    bright = float(g.mean())
    if bright < MIN_BRIGHT:
        return "dark"
    if bright > MAX_BRIGHT:
        return "bright"
    if cv2.Laplacian(g, cv2.CV_64F).var() < MIN_SHARPNESS:
        return "blurry"
    if muzzle_distance(img) > MAX_MUZZLE_DISTANCE:
        return "not_muzzle"
    if n_keypoints < MIN_KEYPOINTS:
        return "far"
    return None


class QualityError(ValueError):
    def __init__(self, problems):
        super().__init__(", ".join(f"{k}:{p}" for k, p in problems))
        self.problems = problems


class DuplicateError(Exception):
    def __init__(self, cid, inliers, info):
        super().__init__(f"Already registered as {cid}")
        self.cid, self.inliers, self.info = cid, inliers, info


class Registry:
    def __init__(self, root="db"):
        self.root = root
        os.makedirs(root, exist_ok=True)
        self._lock = threading.RLock()
        self._cache = {}
        self.reload()

    def _rebuild_index(self):
        self._gi = GalleryIndex()
        for cid, v in self._cache.items():
            for i, f in enumerate(v["feats"]):
                self._gi.add(cid, i, f)

    def reload(self):
        self._cache = {}
        for cid in sorted(os.listdir(self.root)):
            if not COW_ID.match(cid):
                continue
            d = os.path.join(self.root, cid)
            fp = os.path.join(d, "feats.npz")
            if not os.path.isfile(fp):
                continue
            z = np.load(fp, allow_pickle=False)
            feats = [(z[f"p{i}"], z[f"d{i}"]) for i in range(int(z["n"]))]
            with open(os.path.join(d, "info.json"), encoding="utf-8") as f:
                info = json.load(f)
            self._cache[cid] = {"info": info, "feats": feats}
        self._rebuild_index()

    def __len__(self):
        return len(self._cache)

    def cows(self):
        out = [dict(id=c, **v["info"]) for c, v in self._cache.items()]
        return sorted(out, key=lambda c: c.get("registered_at", ""), reverse=True)

    def has(self, cid):
        return isinstance(cid, str) and bool(COW_ID.match(cid)) and cid in self._cache

    def info(self, cid):
        return self._cache[cid]["info"]

    def update_info(self, cid, **changes):
        with self._lock:
            if not self.has(cid):
                return False
            info = dict(self._cache[cid]["info"])
            info.update(changes)
            path = os.path.join(self.root, cid, "info.json")
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
            self._cache[cid]["info"] = info
            return True

    def photo_path(self, cid, i=0):
        if not COW_ID.match(cid) or not isinstance(i, int) or i < 0:
            raise ValueError("bad photo reference")
        return os.path.join(self.root, cid, f"photo_{i}.jpg")

    def delete(self, cid):
        with self._lock:
            if not self.has(cid):
                return False
            shutil.rmtree(os.path.join(self.root, cid), ignore_errors=True)
            del self._cache[cid]
            self._rebuild_index()
            return True

    def _duplicate_of(self, feats, threshold):
        best = None
        for f in feats:
            scores = self._gi.search(f)
            if scores and scores[0][0] >= threshold and (best is None or scores[0][0] > best[1]):
                best = (scores[0][1], scores[0][0])
        return best

    def enroll(self, images, info, threshold=DEFAULT_THRESHOLD):
        good, rejected = [], []
        for k, img in enumerate(images, 1):
            pts, des, gray = extract(img)
            problem = check_quality(img, len(des))
            if problem:
                rejected.append((k, problem))
            else:
                good.append((img, pts, des, gray))
        if not good:
            raise QualityError(rejected)
        with self._lock:
            dup = self._duplicate_of([(p, d) for _, p, d, _ in good], threshold)
            if dup:
                raise DuplicateError(dup[0], dup[1], self._cache[dup[0]]["info"])
            cid = "PA-" + uuid.uuid4().hex[:8].upper()
            while cid in self._cache:
                cid = "PA-" + uuid.uuid4().hex[:8].upper()
            d = os.path.join(self.root, cid)
            os.makedirs(d, exist_ok=True)
            arrays = {}
            for n, (img, pts, des, gray) in enumerate(good):
                cv2.imwrite(os.path.join(d, f"photo_{n}.jpg"), gray)
                cv2.imwrite(os.path.join(d, f"original_{n}.jpg"), img)
                arrays[f"p{n}"], arrays[f"d{n}"] = pts, des
            n = len(good)
            np.savez_compressed(os.path.join(d, "feats.npz"), n=n, **arrays)
            info = dict(info)
            info.update(registered_at=time.strftime("%Y-%m-%d %H:%M"), photos=n)
            with open(os.path.join(d, "info.json"), "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=2)
            self._cache[cid] = {"info": info,
                                "feats": [(arrays[f"p{i}"], arrays[f"d{i}"]) for i in range(n)]}
            self._rebuild_index()
        return cid, rejected

    def identify(self, img, threshold=DEFAULT_THRESHOLD, top_k=3):
        q = extract(img)
        problem = check_quality(img, len(q[1]))
        if problem:
            raise QualityError([(1, problem)])
        with self._lock:
            return self._identify(q, threshold, top_k)

    def _identify(self, q, threshold, top_k):
        scores = self._gi.search(q[:2])
        ranked = [{"id": c, "inliers": s, "confidence": confidence(s, threshold),
                   **self._cache[c]["info"]} for s, c, _ in scores[:top_k]]
        result = {"query_keypoints": len(q[1]), "candidates": ranked, "match": None, "visual": None}
        if scores and scores[0][0] >= threshold:
            s, cid, i = scores[0]
            result["match"] = ranked[0]
            _, pairs = match(q[:2], self._cache[cid]["feats"][i], return_pairs=True)
            ref = cv2.imread(self.photo_path(cid, i), cv2.IMREAD_GRAYSCALE)
            result["visual"] = draw_match(q[2], ref, pairs)
        return result
