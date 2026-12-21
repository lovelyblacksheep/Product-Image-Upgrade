"""Download every model weight into ./models, pinned to exact commits.

Run once with internet access. All other scripts load from ./models with
HF_HUB_OFFLINE=1. Safe to re-run: finished files are not downloaded again.

    python download_models.py            # all models
    python download_models.py flux2 cutout
"""
import json
import sys
from pathlib import Path

from huggingface_hub import snapshot_download

ROOT = Path(__file__).resolve().parent
MODELS = ROOT / "models"

# Commits verified on 2026-12-18. Change only on purpose.
SPECS = {
    "flux2": dict(
        repo_id="black-forest-labs/FLUX.2-klein-4B",
        revision="e7b7dc27f91deacad38e78976d1f2b499d76a294",
        local="FLUX.2-klein-4B",
        # The root flux-2-klein-4b.safetensors is a single-file copy of
        # transformer/; diffusers loads the subfolders.
        ignore=["flux-2-klein-4b.safetensors", "*.jpg"],
    ),
    "cutout": dict(
        repo_id="ZhengPeng7/BiRefNet_HR-matting",
        revision="5d6b6f8adcb5b417c871b1d84ceaae9871355b7f",
        local="BiRefNet_HR-matting",
    ),
    "flux3": dict(
        repo_id="black-forest-labs/flux-3-image-klein",
        revision="3b767ff9b5261d71645e2ec49d87d298d955238d",
        local="flux-3-image-klein",
        # Diffusers (modular_model_index.json) reads transformer/, vae/ and
        # text_encoder/. The root model.safetensors/ae.safetensors are for the
        # BFL reference code; variants/ are fp8/nvfp4, not used (bf16 only).
        allow=["modular_model_index.json", "transformer/*", "vae/*",
               "text_encoder/*", "README.md", "LICENSE.md", "NOTICE.md"],
    ),
    "flux3_pup": dict(
        repo_id="black-forest-labs/flux-3-image-klein-pup",
        revision="a57899549f8f6f64c6c4d88db30827d496ff76d0",
        local="flux-3-image-klein-pup",
    ),
}


def localize_flux3_index():
    """modular_model_index.json points each component at a Hub repo id.
    Write a copy that points at the folders in ./models so loading works
    offline. The original file is kept as modular_model_index.hub.json."""
    d = MODELS / SPECS["flux3"]["local"]
    idx = d / "modular_model_index.json"
    hub = d / "modular_model_index.hub.json"
    if not hub.exists():
        hub.write_text(idx.read_text())
    spec = json.loads(hub.read_text())
    repo_to_dir = {s["repo_id"]: str(MODELS / s["local"]) for s in SPECS.values()}
    for key, val in spec.items():
        if isinstance(val, list) and len(val) == 3 and isinstance(val[2], dict):
            src = val[2].get("pretrained_model_name_or_path")
            if src in repo_to_dir:
                val[2]["pretrained_model_name_or_path"] = repo_to_dir[src]
                val[2]["revision"] = None
    idx.write_text(json.dumps(spec, indent=2))
    print("localized", idx)


def main(names):
    MODELS.mkdir(exist_ok=True)
    record_path = MODELS / "downloaded.json"
    record = json.loads(record_path.read_text()) if record_path.exists() else {}
    for name in names:
        s = SPECS[name]
        print(f"== {name}: {s['repo_id']}@{s['revision'][:10]}", flush=True)
        snapshot_download(
            repo_id=s["repo_id"], revision=s["revision"],
            local_dir=MODELS / s["local"],
            allow_patterns=s.get("allow"), ignore_patterns=s.get("ignore"),
        )
        record[name] = {"repo_id": s["repo_id"], "revision": s["revision"],
                        "path": f"models/{s['local']}"}
        record_path.write_text(json.dumps(record, indent=2))
    if (MODELS / SPECS["flux3"]["local"] / "modular_model_index.json").exists():
        localize_flux3_index()
    print("DONE", names)


if __name__ == "__main__":
    args = sys.argv[1:] or list(SPECS)
    bad = [a for a in args if a not in SPECS]
    if bad:
        sys.exit(f"unknown model(s) {bad}; choose from {list(SPECS)}")
    main(args)
