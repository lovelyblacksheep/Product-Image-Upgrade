"""Product photos: one folder = one product.

Used by the app ONLY for sorting and view labels:
1. sort_photos(): plain code, no AI. Skips thumbnails (very small, or a smaller copy of
   another photo) and near-duplicates (difference hash), keeps at most 8 photos.
2. label_photo(): the FLUX 3 prompt upsampler (a Qwen3.5-9B vision-language model already in
   ./models) answers four yes/no questions about ONE photo; the view label (front, side, back,
   close-up, other) is decided from those answers by plain code.

The fact reading (read_photo, merge_facts, facts_text) was tested and found unreliable for small
badges, length and pockets (output/profiles_probe/evaluation.md). It is kept for reference but the
app never calls it: facts read by a model never go into a prompt.
"""
import csv
import hashlib
import io
import json
import re
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

FIELDS = ["type", "color", "length", "closure", "collar_or_hood", "pockets", "cuffs",
          "logo", "logo_position", "special_points"]
FIELD_LABELS = {"type": "Type", "color": "Color", "length": "Length", "closure": "Closure",
                "collar_or_hood": "Collar or hood", "pockets": "Pockets", "cuffs": "Cuffs",
                "logo": "Logo", "logo_position": "Logo position", "special_points": "Special points"}
VIEWS = ["front", "side", "back", "close-up", "other"]
POSE_VIEWS = ("front", "side", "back")
MAX_READ = 8
MIN_SIDE = 200            # a photo with a shorter side than this is a thumbnail
DUP_BITS = 20             # 16x16 difference hash: at most 20 of 256 bits differ = near-duplicate
THUMB_AREA = 0.5          # a near-duplicate under half the area of the kept photo is its thumbnail
MAX_READ_PIXELS = 1600 * 1600 + 1  # "full useful resolution": native size, larger photos shrunk to this
SCHEMA = 1


# ------------------------------------------------------------------ 1. sort (no AI)

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def open_rgb(path: Path) -> Image.Image:
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            im = Image.alpha_composite(bg, rgba)
        return im.convert("RGB")


def dhash(img: Image.Image, n: int = 16) -> int:
    g = np.asarray(img.convert("L").resize((n + 1, n), Image.Resampling.LANCZOS), dtype=np.int16)
    bits = (g[:, 1:] > g[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def sort_photos(photos):
    """photos: list of dicts with file (served name), name (original name), path, sha256.
    Adds width, height, dhash, status ('kept'|'skipped') and reason. Plain code only."""
    info = []
    for p in photos:
        img = open_rgb(p["path"])
        d = dict(p, width=img.width, height=img.height, dhash=f"{dhash(img):064x}", status="kept", reason=None,
                 bytes=Path(p["path"]).stat().st_size)
        info.append(d)
    # biggest first, so a copy is always compared with the larger photo it came from; at equal size the
    # larger file (less compressed) wins, then the name
    order = sorted(info, key=lambda d: (-d["width"] * d["height"], -d["bytes"], d["name"]))
    kept = []
    for d in order:
        if min(d["width"], d["height"]) < MIN_SIDE:
            d["status"], d["reason"] = "skipped", f"thumbnail: only {d['width']}x{d['height']} px"
            continue
        for k in kept:
            if d["sha256"] == k["sha256"]:
                d["status"], d["reason"] = "skipped", f"exact copy of {k['name']}"
                break
            ar_d, ar_k = d["width"] / d["height"], k["width"] / k["height"]
            bits = bin(int(d["dhash"], 16) ^ int(k["dhash"], 16)).count("1")
            if abs(ar_d - ar_k) / ar_k < 0.05 and bits <= DUP_BITS:
                small = d["width"] * d["height"] < THUMB_AREA * k["width"] * k["height"]
                d["status"] = "skipped"
                d["reason"] = (f"thumbnail of {k['name']}" if small else f"near-duplicate of {k['name']}") + \
                              f" ({bits}/256 hash bits differ)"
                break
        if d["status"] == "kept":
            kept.append(d)
    for d in kept[MAX_READ:]:
        d["status"], d["reason"] = "skipped", f"over the {MAX_READ}-photo limit (the {MAX_READ} largest are read)"
    return sorted(info, key=lambda d: d["name"].lower())


# ------------------------------------------------------------------ 2. read one photo

READ_SYSTEM = """You check product photos of one coat or jacket for an online shop. You see ONE photo.
Report only what you can clearly see in THIS photo. If something is not visible, cut off, or you are not sure, write null. Never guess and never fill in from what coats usually have.
Printed text: quote it only if every letter is large and sharp enough to read with certainty. Otherwise write "small label, text not readable". Never write a brand name that you cannot read in this photo.
Logos and badges: look carefully at the chest, both upper sleeves, the pockets and the hem; a small dark badge on a sleeve counts.
Positions are from the viewer's side: "viewer's left" / "viewer's right".
Describe only the coat. Do not describe the background, the mannequin, a hanger or the photo itself.

Answer with ONE JSON object and nothing else:
{"is_coat_photo": true if the photo shows a coat or jacket (or part of one), else false,
 "whole_coat_visible": true only if BOTH shoulders AND the bottom hem of the coat are inside the photo,
 "facing": "front", "side", "back" or "unclear": which side of the coat faces the camera,
 "on_body": true if the coat is worn by a mannequin or person, false if it lies flat, hangs or floats,
 "shows": "what part of the coat this photo shows, a few words",
 "type": "kind of garment, e.g. padded parka, down puffer jacket, wool overcoat",
 "color": "main color, plus other colors that are clearly part of the coat",
 "length": "only if whole_coat_visible and on_body: where the hem ends on the body (waist, hip, upper thigh, mid-thigh, knee or below knee); otherwise null",
 "closure": "zip, snaps, buttons, toggles, covering flap or placket; open or closed",
 "collar_or_hood": "collar and/or hood: shape, trim, lining color, drawcords",
 "pockets": "every pocket you can see: how many, where, type (flap, zip, patch, welt)",
 "cuffs": "sleeve ends: plain, elastic, rib knit, tab, inner cuff, color",
 "logo": "every logo, patch, badge or label you can see: shape, colors, and text only if clearly readable. Write none only if whole_coat_visible and you see no logo at all",
 "logo_position": "where each logo is on the coat, e.g. upper sleeve at the viewer's right; null if you cannot tell where on the coat it is",
 "special_points": "other details a shopper would notice on the coat: quilting, trim, toggles, stitching, fabric texture"}"""

READ_USER = "This is one product photo. Fill in the JSON from this photo only."

LABEL_SYSTEM = """You sort product photos of coats and jackets for an online shop. You see ONE photo.
Answer four questions about this photo only. Answer with ONE JSON object and nothing else:
{"is_coat_photo": true if the photo shows a coat or jacket (or part of one), else false,
 "whole_coat_visible": true only if BOTH shoulders AND the bottom hem of the coat are inside the photo,
 "facing": "front", "side", "back" or "unclear": which side of the coat faces the camera,
 "on_body": true if the coat is worn by a mannequin, dress form or person, false if it lies flat, hangs or floats}"""

LABEL_USER = "This is one product photo. Answer the four questions."


def label_photo(model, processor, img: Image.Image):
    """One photo -> dict(view, is_coat_photo, whole_coat_visible, facing, on_body, seconds, raw)."""
    small = prepare_for_read(img)
    t = time.time()
    text, n_in = _chat(model, processor, LABEL_SYSTEM,
                       [{"type": "image", "image": small}, {"type": "text", "text": LABEL_USER}], 120)
    obs = {"seconds": round(time.time() - t, 1), "tokens_in": n_in, "read_size": list(small.size)}
    o = observe(text)
    obs.update({k: o.get(k) for k in ("raw", "view", "error", "is_coat_photo", "whole_coat_visible",
                                      "facing", "on_body")})
    return obs


def prepare_for_read(img: Image.Image) -> Image.Image:
    """Native size; photos over about 2.6 MP are shrunk. Never upscaled."""
    if img.width * img.height > MAX_READ_PIXELS:
        s = (MAX_READ_PIXELS / (img.width * img.height)) ** 0.5
        img = img.resize((max(32, int(img.width * s)), max(32, int(img.height * s))), Image.Resampling.LANCZOS)
    return img


def _chat(model, processor, system, content, max_new_tokens):
    import torch
    messages = [{"role": "system", "content": [{"type": "text", "text": system}]},
                {"role": "user", "content": content}]
    inputs = processor.apply_chat_template(messages, add_generation_prompt=True, tokenize=True,
                                           return_dict=True, return_tensors="pt",
                                           enable_thinking=False).to(model.device)
    with torch.inference_mode():
        out = model.generate(**inputs, max_new_tokens=max_new_tokens, do_sample=False)
    n_in = inputs["input_ids"].shape[1]
    return processor.decode(out[0, n_in:], skip_special_tokens=True).strip(), n_in


def parse_json(text: str):
    """The model's answer as one dict. The upsampler model sometimes writes each field as its
    own small object ({"view": ...}, {"type": ...}, ...); those pieces are joined."""
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    dec, out, i, found = json.JSONDecoder(), {}, 0, False
    while True:
        a = t.find("{", i)
        if a < 0:
            break
        try:
            obj, end = dec.raw_decode(t[a:])
        except ValueError:
            i = a + 1
            continue
        if isinstance(obj, dict):
            out.update(obj)
            found = True
        i = a + end
    # Fallback for small format slips (e.g. a missing comma): pick up each "key": value pair.
    for m in re.finditer(r'"([a-z_]+)"\s*:\s*(true|false|null|"(?:[^"\\]|\\.)*")', t):
        k, v = m.group(1), m.group(2)
        if k in out:
            continue
        out[k] = True if v == "true" else False if v == "false" else None if v == "null" else json.loads(v)
        found = True
    if not found:
        raise ValueError("no JSON object in the answer")
    return out


def clean_value(v):
    if v is None:
        return None
    if isinstance(v, list):
        v = "; ".join(str(x).strip() for x in v if x and str(x).strip().lower() not in ("null", "none"))
    v = str(v).strip()
    low = v.lower().rstrip(".")
    if low in ("", "null", "none", "n/a", "unknown") or low.startswith(("not visible", "not shown", "cannot")):
        return None
    return v


def read_photo(model, processor, img: Image.Image):
    """One photo -> dict(view, shows, <fields>, seconds, tokens_in, read_size, raw)."""
    small = prepare_for_read(img)
    t = time.time()
    text, n_in = _chat(model, processor, READ_SYSTEM,
                       [{"type": "image", "image": small}, {"type": "text", "text": READ_USER}], 700)
    secs = time.time() - t
    obs = {"seconds": round(secs, 1), "tokens_in": n_in, "read_size": list(small.size)}
    obs.update(observe(text))
    return obs


def observe(text):
    """The model's raw answer for one photo -> view label (decided here) and facts."""
    obs = {"raw": text}
    try:
        d = parse_json(text)
    except ValueError as e:
        obs.update(view="other", error=f"answer could not be read ({e})")
        return obs
    # the view label is decided here from plain yes/no answers, not by the model in one word
    for k in ("is_coat_photo", "whole_coat_visible", "on_body"):
        obs[k] = d.get(k) is True or str(d.get(k)).lower() == "true"
    obs["facing"] = str(d.get("facing", "unclear")).strip().lower()
    if not obs["is_coat_photo"]:
        obs["view"] = "other"
    elif not obs["whole_coat_visible"]:
        obs["view"] = "close-up"
    else:
        obs["view"] = obs["facing"] if obs["facing"] in POSE_VIEWS else "other"
    obs["shows"] = clean_value(d.get("shows"))
    for f in FIELDS:
        obs[f] = clean_value(d.get(f))
    if obs["view"] not in POSE_VIEWS or not obs["on_body"]:
        obs["length"] = None  # length is only judged on a whole coat worn by a mannequin or person
    if obs["view"] not in POSE_VIEWS and obs["logo"] and obs["logo"].lower().startswith("none"):
        obs["logo"] = None    # a close-up cannot say the coat has no logo
    return obs


# ------------------------------------------------------------------ 3. merge (plain code)

WHOLE_ONLY = ("length", "logo_position", "closure")   # need a whole-coat view
DETAIL = ("collar_or_hood", "pockets", "cuffs", "logo", "special_points")  # close-ups add to these
BASIC_COLORS = ["black", "white", "grey", "gray", "charcoal", "navy", "blue", "red", "orange", "rust", "brown",
                "tan", "beige", "camel", "green", "olive", "khaki", "yellow", "pink", "purple", "burgundy", "cream"]


def _quotes(text):
    return {q.strip().upper() for q in re.findall(r'"([^"]{2,})"', text or "")}


def _colors(text):
    t = (text or "").lower().replace("gray", "grey")
    return {c.replace("gray", "grey") for c in BASIC_COLORS if re.search(rf"\b{c}\b", t)}


def merge_facts(notes):
    """notes: list of (photo_id, obs, pixels). Plain rules, no model, so nothing can be added here:
    whole-coat facts come from the main view (largest front, else back, else side); close-ups add
    detail; disagreements become needs_check with both values kept."""
    whole = [(pid, o, px) for pid, o, px in notes if o.get("view") in POSE_VIEWS]
    close = [(pid, o, px) for pid, o, px in notes if o.get("view") == "close-up"]
    rank = {"front": 0, "back": 1, "side": 2}
    whole.sort(key=lambda t: (rank[t[1]["view"]], -t[2]))
    main = whole[0] if whole else None
    facts = {}
    for f in FIELDS:
        fact = {"value": None, "sources": [], "needs_check": False, "check": None, "edited": False}
        pool = whole if f in WHOLE_ONLY else whole + close
        if main and main[1].get(f):
            fact["value"], fact["sources"] = main[1][f], [main[0]]
        elif f not in WHOLE_ONLY:
            src = next(((pid, o) for pid, o, _ in pool if o.get(f)), None)
            if src:
                fact["value"], fact["sources"] = src[1][f], [src[0]]
        if f in DETAIL:
            for pid, o, _ in close:
                v = o.get(f)
                if v and pid not in fact["sources"]:
                    if fact["value"] and fact["value"].lower().startswith("none"):
                        fact.update(needs_check=True,
                                    check=f"{fact['sources'][0]} shows no logo, but {pid} shows one.")
                        fact["value"], fact["sources"] = v, [pid]
                    else:
                        fact["value"] = f"{fact['value'].rstrip('.')}. Close-up {pid}: {v}" if fact["value"] else v
                        fact["sources"].append(pid)
        # disagreements between photos
        vals = [(pid, o[f]) for pid, o, _ in pool if o.get(f)]
        if f == "length":
            ls = {v.split()[0].lower().strip(",.") for _, v in vals}
            if len(ls) > 1:
                fact.update(needs_check=True, check="Whole views give different lengths: " +
                            "; ".join(f"{p}: {v}" for p, v in vals))
                fact["value"] = " or ".join(f"{v} ({p})" for p, v in vals)
                fact["sources"] = [p for p, _ in vals]
        if f == "color" and len(vals) > 1:
            base = _colors(vals[0][1])
            other = [(p, v) for p, v in vals[1:] if _colors(v) and base and not (_colors(v) & base)]
            if other:
                fact.update(needs_check=True, check="Photos show different colors: " +
                            "; ".join(f"{p}: {v}" for p, v in [vals[0]] + other))
        if f == "logo":
            texts = {p: _quotes(v) for p, v in vals if _quotes(v)}
            allq = [q for qs in texts.values() for q in qs]
            if len(texts) > 1 and len(set(allq)) > 1:
                # different photos quote different text: one of them may be misread
                fact.update(needs_check=True, check="Photos read different text: " +
                            "; ".join(f"{p}: {', '.join(sorted(qs))}" for p, qs in texts.items()))
        facts[f] = fact
    return facts


# ------------------------------------------------------------------ profile helpers

def new_profile(name):
    return {"schema": SCHEMA, "product": name, "photos": [], "observations": {},
            "facts": {f: {"value": None, "sources": [], "needs_check": False, "check": None, "edited": False}
                      for f in FIELDS},
            "read": None, "history": []}


def kept(profile):
    return [p for p in profile["photos"] if p["status"] == "kept"]


def photo_view(p):
    return p.get("view_user") or p.get("view") or None


def view_photo(profile, view):
    """The photo used for a pose of this view: a kept photo with this label, the largest one."""
    c = [p for p in kept(profile) if photo_view(p) == view]
    return max(c, key=lambda p: p["width"] * p["height"]) if c else None


def facts_text(profile, include_unchecked=False):
    """The coat facts sent to the image model. Facts that need a check are left out
    until the user confirms or edits them (never guess)."""
    f = profile["facts"]

    def v(k):
        e = f.get(k) or {}
        if not e.get("value"):
            return None
        if e.get("needs_check") and not e.get("edited") and not include_unchecked:
            return None
        return e["value"].rstrip(".")

    parts = []
    head = ", ".join(x for x in (v("type"), v("color")) if x)
    if head:
        parts.append(head[0].upper() + head[1:])
    for k, lab in (("length", "Length"), ("closure", "Closure"), ("collar_or_hood", "Collar or hood"),
                   ("pockets", "Pockets"), ("cuffs", "Cuffs")):
        if v(k):
            parts.append(f"{lab}: {v(k)}")
    if v("logo"):
        parts.append(f"Logo: {v('logo')}" + (f", {v('logo_position')}" if v("logo_position") else ""))
    if v("special_points"):
        parts.append(f"Also: {v('special_points')}")
    return ". ".join(parts) + ("." if parts else "")


CSV_COLS = ["product_id", "name", "status", "photos_kept", "photos_skipped", "front", "side", "back", "close_ups"] + \
           FIELDS + ["needs_check", "edited", "facts_text", "read_seconds", "updated"]


def csv_row(pid, name, status, profile, updated):
    ks = kept(profile)
    vp = {v: (view_photo(profile, v) or {}).get("name") for v in POSE_VIEWS}
    r = {"product_id": pid, "name": name, "status": status, "photos_kept": len(ks),
         "photos_skipped": len(profile["photos"]) - len(ks), **vp,
         "close_ups": " | ".join(p["name"] for p in ks if photo_view(p) == "close-up"),
         "needs_check": " ".join(k for k, e in profile["facts"].items() if e.get("needs_check") and not e.get("edited")),
         "edited": " ".join(k for k, e in profile["facts"].items() if e.get("edited")),
         "facts_text": facts_text(profile),
         "read_seconds": (profile.get("read") or {}).get("seconds_total"),
         "updated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(updated))}
    for f in FIELDS:
        r[f] = profile["facts"][f]["value"]
    return r


def write_csv(path: Path, rows):
    tmp = path.with_suffix(".csv.part")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLS)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    tmp.replace(path)
