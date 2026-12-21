"""BiRefNet_HR-matting background removal, loaded from ./models (offline).
Shared by prepare_coats.py, finish.py and the web app.

Follows the model card: input resized to 2048x2048, ImageNet normalization,
fp16 on CUDA, sigmoid of the last output. The matte is resized back to the
image size; the image itself is never resized.
"""
import os

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
BIREFNET_DIR = ROOT / "models" / "BiRefNet_HR-matting"


def load_birefnet(device="cuda"):
    import torch
    from transformers import AutoModelForImageSegmentation
    m = AutoModelForImageSegmentation.from_pretrained(str(BIREFNET_DIR), trust_remote_code=True)
    m = m.to(device).eval()
    if device == "cuda":
        m = m.half()
    torch.set_float32_matmul_precision("high")
    return m


def alpha_matte(model, image: Image.Image, size=2048) -> np.ndarray:
    """Foreground alpha in [0, 1], same height x width as the image."""
    import torch
    from torchvision import transforms
    tf = transforms.Compose([
        transforms.Resize((size, size)),
        transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])
    dev = next(model.parameters()).device
    dtype = next(model.parameters()).dtype
    x = tf(image.convert("RGB")).unsqueeze(0).to(dev, dtype)
    with torch.no_grad():
        pred = model(x)[-1].sigmoid()[0, 0].float().cpu().numpy()
    a = Image.fromarray((pred * 255).clip(0, 255).astype(np.uint8)).resize(image.size, Image.BILINEAR)
    return np.asarray(a).astype(np.float32) / 255.0


def on_white(image: Image.Image, alpha: np.ndarray) -> Image.Image:
    rgb = np.asarray(image.convert("RGB")).astype(np.float32)
    out = rgb * alpha[..., None] + 255.0 * (1 - alpha[..., None])
    return Image.fromarray(out.round().clip(0, 255).astype(np.uint8))


def with_alpha(image: Image.Image, alpha: np.ndarray) -> Image.Image:
    rgba = image.convert("RGBA")
    rgba.putalpha(Image.fromarray((alpha * 255).round().clip(0, 255).astype(np.uint8)))
    return rgba
