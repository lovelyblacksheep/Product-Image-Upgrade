"""Build the blind review page for a run: output/review.html.

Each result is shown beside the original coat photo, in random order, with
size and seed hidden (images are copied under random ids). Brown images use
the restore_patch.py version when it exists; images whose patch could not be
restored are marked "patch not restored". Pass/fail per criterion is kept in
the browser (localStorage) and exported as CSV. The id -> file key is written
to <run>/review_key.csv and is not linked from the page.

    python make_review.py --run output/pilot
"""
import argparse
import csv
import html
import json
import random
import secrets
import shutil
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"
CRITERIA = ["shape", "color", "length", "pockets", "hood/collar", "badge/patch", "added details", "mannequin"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default=str(OUT / "pilot"))
    ap.add_argument("--seed", type=int, default=None, help="shuffle seed (default: random)")
    args = ap.parse_args()
    run = Path(args.run)
    img_dir = OUT / "review_img"
    if img_dir.exists():
        shutil.rmtree(img_dir)
    img_dir.mkdir(parents=True)

    items = []
    for j in sorted(run.glob("*/*/*.json")):
        if j.parts[-3] == "restored":
            continue
        d = json.loads(j.read_text(encoding="utf-8"))
        src = ROOT / d["output"]["path"]
        status = ""
        rj = run / "restored" / d["coat"] / f"{src.stem}__restored.json"
        if rj.exists():
            r = json.loads(rj.read_text(encoding="utf-8"))
            if r["patch"].get("replaced"):
                src = ROOT / r["restored"]
            else:
                status = "patch not restored"
        items.append((d, src, status))

    rng = random.Random(args.seed)
    rng.shuffle(items)
    coats = {}
    cards, key_rows = [], []
    for d, src, status in items:
        rid = secrets.token_hex(4)
        # JPEG q95 copies keep the page light; the review compares shapes and colors.
        with Image.open(src) as im:
            im.convert("RGB").save(img_dir / f"{rid}.jpg", quality=95)
        coat = d["coat"]
        if coat not in coats:
            orig = ROOT / "input" / "coats" / coat / "front.jpg"
            shutil.copy(orig, img_dir / f"coat_{coat}.jpg")
            coats[coat] = f"review_img/coat_{coat}.jpg"
        key_rows.append({"id": rid, "coat": coat, "pose": d["pose"], "seed": d["seed"],
                         "size": f"{d['output']['size'][0]}x{d['output']['size'][1]}",
                         "image": Path(d["output"]["path"]).as_posix(),
                         "reviewed_file": src.relative_to(ROOT).as_posix(), "patch_status": status or
                         ("restored" if "restored" in src.name else "")})
        radios = "".join(
            f'<div class="crit"><span>{c}</span>'
            f'<label><input type="radio" name="{rid}|{c}" value="pass">pass</label>'
            f'<label><input type="radio" name="{rid}|{c}" value="fail">fail</label></div>' for c in CRITERIA)
        badge = f'<div class="warn">{html.escape(status)}</div>' if status else ""
        cards.append(
            f'<div class="card" data-id="{rid}" data-coat="{html.escape(coat)}" data-pose="{html.escape(d["pose"])}">'
            f'<div class="head"><b>{html.escape(coat)}</b> · {html.escape(d["pose"])} · <span class="rid">#{rid}</span>{badge}</div>'
            f'<div class="pair"><img src="{coats[coat]}" class="orig" title="original coat photo">'
            f'<img src="review_img/{rid}.jpg" class="res" title="result"></div>'
            f'<div class="form">{radios}<input class="note" placeholder="note" data-id="{rid}"></div></div>')

    with open(run / "review_key.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(key_rows[0]))
        w.writeheader()
        w.writerows(key_rows)

    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Pilot review</title>
<style>
body{{font:14px system-ui,sans-serif;margin:0;background:#eee;color:#222}}
header{{position:sticky;top:0;background:#fff;padding:10px 16px;border-bottom:1px solid #ccc;z-index:5;display:flex;gap:16px;align-items:center}}
main{{display:grid;grid-template-columns:repeat(auto-fill,minmax(560px,1fr));gap:14px;padding:14px}}
.card{{background:#fff;border-radius:6px;padding:10px}} .card.done{{outline:3px solid #2a7a2a}}
.head{{margin-bottom:6px}} .rid{{color:#888}} .warn{{display:inline-block;margin-left:8px;background:#c0392b;color:#fff;padding:1px 6px;border-radius:3px}}
.pair{{display:flex;gap:6px}} .pair img{{width:50%;height:380px;object-fit:contain;background:#f6f6f6;cursor:zoom-in;border:1px solid #ddd}}
.form{{display:grid;grid-template-columns:1fr 1fr;gap:2px 12px;margin-top:6px}} .crit{{display:flex;gap:8px}} .crit span{{width:100px}}
.note{{grid-column:1/3;margin-top:4px}}
#zoom{{position:fixed;inset:0;background:rgba(0,0,0,.92);display:none;z-index:10}}
#zoom .panes{{display:flex;height:100%}} #zoom .pane{{flex:1;overflow:hidden;position:relative;border-right:1px solid #444}}
#zoom img{{position:absolute;left:0;top:0;transform-origin:0 0;user-select:none;-webkit-user-drag:none}}
#zoom .hint{{position:absolute;bottom:10px;left:10px;color:#ccc;z-index:11}}
button{{padding:6px 12px}}
</style></head><body>
<header><b>Pilot review</b><span id="count"></span>
<button onclick="exportCsv()">Export CSV</button>
<span style="color:#666">Answers are saved in this browser. Click an image to zoom (wheel = zoom, drag = pan, Esc = close).</span></header>
<main>{''.join(cards)}</main>
<div id="zoom"><div class="panes"><div class="pane"><img id="za"></div><div class="pane"><img id="zb"></div></div>
<div class="hint">original | result · wheel zoom · drag pan · Esc close</div></div>
<script>
const CRIT={json.dumps(CRITERIA)};
const KEY='pilot-review-v1';
let store=JSON.parse(localStorage.getItem(KEY)||'{{}}');
function save(){{localStorage.setItem(KEY,JSON.stringify(store));refresh();}}
document.querySelectorAll('input[type=radio]').forEach(r=>{{
  const [id,c]=r.name.split('|'); if(store[id]&&store[id][c]===r.value) r.checked=true;
  r.addEventListener('change',()=>{{(store[id]=store[id]||{{}})[c]=r.value;save();}});
}});
document.querySelectorAll('.note').forEach(n=>{{const id=n.dataset.id; n.value=(store[id]||{{}}).note||'';
  n.addEventListener('input',()=>{{(store[id]=store[id]||{{}}).note=n.value;save();}});}});
function refresh(){{let done=0,cards=document.querySelectorAll('.card');
  cards.forEach(c=>{{const s=store[c.dataset.id]||{{}};const ok=CRIT.every(k=>s[k]);c.classList.toggle('done',ok);done+=ok;}});
  document.getElementById('count').textContent=done+' / '+cards.length+' reviewed';}}
refresh();
function exportCsv(){{
  const rows=[['id','coat','pose',...CRIT,'all_pass','note']];
  document.querySelectorAll('.card').forEach(c=>{{const s=store[c.dataset.id]||{{}};
    const all=CRIT.every(k=>s[k]==='pass')?'yes':(CRIT.every(k=>s[k])?'no':'');
    rows.push([c.dataset.id,c.dataset.coat,c.dataset.pose,...CRIT.map(k=>s[k]||''),all,(s.note||'').replace(/"/g,'""')]);}});
  const csv=rows.map(r=>r.map(v=>'"'+v+'"').join(',')).join('\\n');
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([csv],{{type:'text/csv'}}));
  a.download='pilot_review.csv';a.click();}}
// linked zoom and pan
const Z=document.getElementById('zoom'),A=document.getElementById('za'),B=document.getElementById('zb');
let s=1,x=0,y=0,drag=null;
function apply(){{for(const im of [A,B]){{const p=im.parentElement;
  const fit=Math.min(p.clientWidth/im.naturalWidth,p.clientHeight/im.naturalHeight);
  im.style.width=im.naturalWidth*fit+'px';im.style.transform=`translate(${{x}}px,${{y}}px) scale(${{s}})`;}}}}
document.querySelectorAll('.pair img').forEach(im=>im.addEventListener('click',()=>{{
  const pair=im.parentElement.querySelectorAll('img');A.src=pair[0].src;B.src=pair[1].src;s=1;x=0;y=0;Z.style.display='block';
  let n=0;for(const i of [A,B]) i.onload=()=>{{if(++n==2)apply();}};}}));
Z.addEventListener('wheel',e=>{{e.preventDefault();const r=e.target.closest('.pane').getBoundingClientRect();
  const mx=e.clientX-r.left,my=e.clientY-r.top,f=e.deltaY<0?1.2:1/1.2;x=mx-(mx-x)*f;y=my-(my-y)*f;s*=f;apply();}},{{passive:false}});
Z.addEventListener('mousedown',e=>{{drag=[e.clientX-x,e.clientY-y];e.preventDefault();}});
addEventListener('mousemove',e=>{{if(drag){{x=e.clientX-drag[0];y=e.clientY-drag[1];apply();}}}});
addEventListener('mouseup',()=>drag=null);
addEventListener('keydown',e=>{{if(e.key==='Escape')Z.style.display='none';}});
Z.addEventListener('dblclick',()=>Z.style.display='none');
</script></body></html>"""
    (OUT / "review.html").write_text(page, encoding="utf-8")
    print(f"wrote {OUT / 'review.html'} ({len(cards)} images) and {run / 'review_key.csv'}")


if __name__ == "__main__":
    main()
