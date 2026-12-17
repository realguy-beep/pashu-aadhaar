import os
import random
import shutil
import sys

import cv2

import pashu_core as pc

HERE = os.path.dirname(os.path.abspath(__file__))
N_COWS = 20

OWNERS = ["Bhupen Das", "Anima Bora", "Hemanta Kalita", "Rupjyoti Saikia", "Dipali Gogoi", "Pranab Baruah", "Junali Hazarika", "Mukut Nath", "Rina Deka", "Abdul Hakim", "Bina Borah", "Jiten Rabha", "Lakhi Boro", "Monuj Medhi", "Pallabi Sarma", "Dulal Mili", "Kabita Pegu", "Nirmal Tamuli", "Rashida Begum", "Tarun Mahanta"]
VILLAGES = ["Hajo, Kamrup", "Raha, Nagaon", "Barpeta Road, Barpeta", "Titabor, Jorhat", "Moran, Dibrugarh", "Mangaldai, Darrang", "Bokakhat, Golaghat", "Rangia, Kamrup", "Dhekiajuli, Sonitpur", "Bilasipara, Dhubri"]
BREEDS = ["Lakhimi", "Assam Local", "Jersey cross", "HF cross", "Lakhimi", "Sahiwal cross", "Assam Local", "Jersey cross", "Lakhimi", "Red Sindhi cross"]
INSURANCE = ["Insured", "Insured", "Not insured", "Claim pending"]


def small(path, max_side=900):
    img = pc.load_image(path)
    s = max_side / max(img.shape[:2])
    return cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else img


def photos(root, cow):
    d = os.path.join(root, cow)
    return sorted(os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith((".jpg", ".png")))


def main(root):
    random.seed(2026)
    for d in ("demo_db", "demo_photos"):
        shutil.rmtree(os.path.join(HERE, d), ignore_errors=True)
    reg = pc.Registry(os.path.join(HERE, "demo_db"))
    out = os.path.join(HERE, "demo_photos")
    for sub in ("registered", "unregistered", "duplicate"):
        os.makedirs(os.path.join(out, sub))

    skip = {"cattle_4451", "cattle_4454", "cattle_5407", "cattle_6011"}
    cows = sorted(c for c in os.listdir(root) if c not in skip and len(photos(root, c)) >= 6)
    random.shuffle(cows)
    candidates = ["cattle_4451"] + cows
    k = 0
    while k < N_COWS:
        cow = candidates.pop(0)
        ps = photos(root, cow)
        random.shuffle(ps)
        info = dict(owner=OWNERS[k], phone="", village=VILLAGES[k % len(VILLAGES)],
                    species="Cow", breed=BREEDS[k % len(BREEDS)], tag="",
                    insurance=INSURANCE[k % len(INSURANCE)], source=cow)
        enrolled, used = [], 0
        for p in ps:
            if len(enrolled) == 3:
                break
            used += 1
            img = small(p)
            if not pc.check_quality(img, len(pc.extract(img)[1])):
                enrolled.append(img)
        if len(enrolled) < 3:
            continue
        cid, _ = reg.enroll(enrolled, info)
        for j, p in enumerate(ps[used:used + 2]):
            cv2.imwrite(os.path.join(out, "registered", f"{cid}_{OWNERS[k].split()[0]}_{j + 1}.jpg"),
                        small(p, 800))
        print(f"{cid}  {OWNERS[k]:<18} {cow}")
        k += 1
    unregistered = candidates[:5]

    for cow in unregistered:
        cv2.imwrite(os.path.join(out, "unregistered", f"unknown_{cow}.jpg"), small(photos(root, cow)[0], 800))
    for j, p in enumerate(photos(root, "cattle_4454")[-3:]):
        cv2.imwrite(os.path.join(out, "duplicate", f"same_as_{OWNERS[0].split()[0]}_{j + 1}.jpg"), small(p, 800))
    print(f"\nDemo registry: {len(reg)} cows in demo_db/, test photos in demo_photos/")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python seed_demo.py path/to/BeefCattle_Muzzle_Individualized")
    main(sys.argv[1])
