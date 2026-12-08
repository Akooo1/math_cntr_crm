"""Procedural sky for the Sky theme: deep blue at the top, cumulus clouds below.

    uv run --no-project --with numpy --with pillow python -I scripts/make_sky.py static/img/sky.webp

Prints the darkest pixel: put it into --sky-darkest in assets/app.css (contrast test)."""

import sys

import numpy as np
from PIL import Image, ImageFilter

W, H = 2400, 1350
rng = np.random.default_rng(7)


def value_noise(w, h, cell):
    gw, gh = w // cell + 2, h // cell + 2
    grid = rng.random((gh, gw))
    ys = np.linspace(0, gh - 2, h, endpoint=False)
    xs = np.linspace(0, gw - 2, w, endpoint=False)
    y0, x0 = ys.astype(int), xs.astype(int)
    fy, fx = ys - y0, xs - x0
    fy = fy * fy * (3 - 2 * fy)
    fx = fx * fx * (3 - 2 * fx)
    a = grid[np.ix_(y0, x0)]
    b = grid[np.ix_(y0, x0 + 1)]
    c = grid[np.ix_(y0 + 1, x0)]
    d = grid[np.ix_(y0 + 1, x0 + 1)]
    top = a + (b - a) * fx[None, :]
    bot = c + (d - c) * fx[None, :]
    return top + (bot - top) * fy[:, None]


def fbm(w, h, base, octaves, gain=0.5):
    total, amp, norm, cell = np.zeros((h, w)), 1.0, 0.0, base
    for _ in range(octaves):
        total += amp * value_noise(w, h, max(cell, 2))
        norm += amp
        amp *= gain
        cell //= 2
    return total / norm


y = np.linspace(0, 1, H)[:, None]
x = np.linspace(0, 1, W)[None, :]

# Sky gradient: deep blue top -> brighter blue -> pale near the horizon.
top = np.array([10, 52, 160]) / 255
mid = np.array([38, 110, 220]) / 255
low = np.array([120, 170, 238]) / 255
t = y
sky = np.where(
    t[..., None] < 0.55,
    top + (mid - top) * (t[..., None] / 0.55),
    mid + (low - mid) * ((t[..., None] - 0.55) / 0.45),
)
sky = np.broadcast_to(sky, (H, W, 3)).copy()

# Cumulus: dense low, sparse high; a soft band of wisps in the middle.
n = fbm(W, H, 320, 7, 0.55)
density = np.clip((y - 0.25) / 0.6, 0, 1) ** 1.2  # more clouds towards the bottom
density = density + 0.35 * np.exp(-((y - 0.42) ** 2) / 0.006) * (0.6 + 0.4 * np.sin(x * 9))
cover = np.clip((n - (0.60 - 0.30 * density)) * 5.5, 0, 1) ** 0.9
wisp = fbm(W, H, 600, 5, 0.6)
wisp = np.clip((wisp - 0.55) * 2.2, 0, 1) * np.exp(-((y - 0.3) ** 2) / 0.02) * 0.55
cloud = np.clip(cover + wisp, 0, 1)

# Light from above: cloud tops white, undersides pale blue (never lavender).
shade = fbm(W, H, 110, 6, 0.55)
lit = np.clip(0.55 + 0.45 * (1 - y) * 0.6 + 0.5 * (shade - 0.45), 0, 1)[..., None]
white = np.array([1.0, 1.0, 1.0])
belly = np.array([0.80, 0.87, 0.97])
cloud_col = belly + (white - belly) * lit
img = sky * (1 - cloud[..., None]) + cloud_col * cloud[..., None]

out = Image.fromarray((np.clip(img, 0, 1) * 255).astype(np.uint8))
out = out.filter(ImageFilter.GaussianBlur(0.8))
out.save(sys.argv[1], "WEBP", quality=80, method=6)
arr = np.asarray(out).reshape(-1, 3)
lum = arr @ np.array([0.2126, 0.7152, 0.0722])
dark = arr[lum.argmin()]
print("saved", sys.argv[1], "darkest #{:02x}{:02x}{:02x}".format(*dark))
