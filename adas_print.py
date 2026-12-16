#!/usr/bin/env python3
"""
One continuous thermal print:

    [ top logo PNG, full width          ]
    [ ADAS frame, full width            ]
    [ hardwear.io NL 2026               ]
    [ bottom logo PNG, scaled vs. top    ]   (GAP px between each part)

Usage:
    python3 adas_print.py frame.hex --top chv.png --bottom hwio.png --bottom-level 215 --bottom-scale 0.5
    python3 adas_print.py frame.hex --top chv.png --bottom hardwear.png --preview out.png

The frame can be a raw binary dump (3440 bytes) or a hex text dump.
For the caption font on the Pi:  sudo apt install fonts-freefont-ttf
"""
import argparse
import os
import signal
import sys
import time

from PIL import Image, ImageDraw, ImageFont, ImageOps

PORT = "/dev/usb/lp1"
WIDTH = 384                     # printable dots on 58 mm paper
CHUNK = 24                      # rows per raster block
SRC_W, SRC_H = 80, 43
ROTATE = 180                    # test frame comes from an upside-down sensor

CAPTION_SUFFIX = ""

GAP = 6                         # px between every part of the print
SIDE_MARGIN = 4                 # px left/right of the caption

FONTS = [                       # Helvetica-style bold, closest match first
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "/usr/share/fonts/opentype/urw-base35/NimbusSans-Bold.otf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def font(size):
    for path in FONTS:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def threshold(img, level=140):
    return img.point(lambda v: 255 if v > level else 0, "1")


def to_width(img, width=WIDTH):
    h = max(1, round(img.height * width / img.width))
    return img.resize((width, h), Image.LANCZOS)


# ---------- parts ----------------------------------------------------------

def logo_block(path, alpha_ink=False, level=140, height=None):
    """A logo PNG, white border trimmed, crisp black/white.

    Full paper width by default; with height, scaled to that height
    (never wider than the paper) and centered.
    """
    img = Image.open(path).convert("RGBA")
    if alpha_ink:   # logo drawn for dark backgrounds: every opaque pixel is ink
        gray = ImageOps.invert(img.getchannel("A"))
    else:           # normal logo: flatten transparency onto white paper
        flat = Image.alpha_composite(Image.new("RGBA", img.size, "white"), img)
        gray = flat.convert("L")
    gray = gray.crop(gray.point(lambda v: 255 if v < 235 else 0).getbbox())
    if height is None:
        return threshold(to_width(gray), level)
    w = min(WIDTH, round(gray.width * height / gray.height))
    h = height if w < WIDTH else round(gray.height * WIDTH / gray.width)
    logo = threshold(gray.resize((w, h), Image.LANCZOS), level)
    block = Image.new("1", (WIDTH, h), 1)
    block.paste(logo, ((WIDTH - w) // 2, 0))
    return block


def load_frame(path):
    raw = open(path, "rb").read()
    try:                                       # hex text dump?
        data = bytes.fromhex(raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):   # no: raw binary
        data = raw
    if len(data) != SRC_W * SRC_H:
        sys.exit(f"expected {SRC_W * SRC_H} bytes, got {len(data)}")
    img = Image.frombytes("L", (SRC_W, SRC_H), data)
    return img.rotate(ROTATE) if ROTATE else img


def caption():
    """Official wordmark followed by CAPTION_SUFFIX in a matching font."""
    max_w = WIDTH - 2 * SIDE_MARGIN

    if args.wordmark is None:
        args.wordmark = ""
    if not os.path.exists(args.wordmark):
        if args.wordmark != "":
            size = 8
            while font(size + 1).getlength(args.wordmark) <= max_w:
                size += 1
        else:
            size=0
        f = font(size)
        img = Image.new("L", (max_w, f.getbbox(args.wordmark)[3]), 255)
        ImageDraw.Draw(img).text((max_w // 2, 0), args.wordmark,
                                 font=f, fill=0, anchor="mt")
        return threshold(img)

    alpha = Image.open(args.wordmark).convert("RGBA").getchannel("A")
    alpha = alpha.crop(alpha.getbbox())
    wm = ImageOps.invert(alpha)                # every opaque pixel -> black ink
    letter_h = wm.height                       # ascender height of "h" / "d"

    def cap_h(sz):
        b = font(sz).getbbox("N")
        return b[3] - b[1]
    size = 8
    while cap_h(size + 1) <= letter_h:         # capitals as tall as "h"
        size += 1
    f = font(size)
    space = int(f.getlength(" "))

    full = Image.new("L", (wm.width + space + int(f.getlength(CAPTION_SUFFIX)),
                           letter_h), 255)
    full.paste(wm, (0, 0))
    ImageDraw.Draw(full).text((wm.width + space, letter_h), CAPTION_SUFFIX,
                              font=f, fill=0, anchor="ls")   # shared baseline
    return threshold(to_width(full, max_w), 128)


def adas_block(frame):
    photo = to_width(frame)                    # 80x43 -> 384x206
    photo = ImageOps.autocontrast(photo, cutoff=1).convert("1")  # dithered
    cap = caption()
    block = Image.new("1", (WIDTH, photo.height + GAP + cap.height), 1)
    block.paste(photo, (0, 0))
    block.paste(cap, ((WIDTH - cap.width) // 2, photo.height + GAP))
    return block


def stack(parts, gap=GAP):
    """Glue the parts top to bottom with gap px of white between them."""
    out = Image.new("1", (WIDTH, sum(p.height for p in parts) + gap * (len(parts) - 1)), 1)
    y = 0
    for p in parts:
        out.paste(p, (0, y))
        y += p.height + gap
    return out


# ---------- printer --------------------------------------------------------

def raster_blocks(img):
    width_bytes = WIDTH // 8
    for y in range(0, img.height, CHUNK):
        strip = img.crop((0, y, WIDTH, min(y + CHUNK, img.height)))
        rows = strip.height
        data = bytes(b ^ 0xFF for b in strip.tobytes())   # 1 = black on paper
        yield b"\x1dv0\x00" + bytes([width_bytes, 0, rows & 0xFF, rows >> 8]) + data


def send(img, delay=0.05, timeout=10):
    """Send to the printer, with progress and a timeout instead of hanging."""
    def stuck(signum, frame):
        raise TimeoutError

    signal.signal(signal.SIGALRM, stuck)
    blocks = list(raster_blocks(img))
    print(f"opening {PORT} ...", flush=True)
    with open(PORT, "wb", buffering=0) as p:
        p.write(b"\x1b@")
        for i, block in enumerate(blocks, 1):
            signal.alarm(timeout)
            try:
                p.write(block)
            except TimeoutError:
                sys.exit(f"\nprinter stopped accepting data at row {(i - 1) * CHUNK} "
                         f"of {img.height} - see dmesg | tail")
            finally:
                signal.alarm(0)
            print(f"\rrow {min(i * CHUNK, img.height)}/{img.height}", end="", flush=True)
            time.sleep(delay)
        p.write(b"\n\n\n\n")                 # feed only once, at the very end
    print("\ndone")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("frame", help="raw .bin or hex .txt, 80x43 8-bit gray")
    ap.add_argument("--top", required=True, help="logo printed above (e.g. CHV)")
    ap.add_argument("--bottom", required=True, help="logo printed below (e.g. hardwear.io)")
    ap.add_argument("--wordmark", help="Wordmark image, optionnal")
    ap.add_argument("--top-alpha-ink", action="store_true",
                    help="top logo is light-on-transparent: print opaque pixels black")
    ap.add_argument("--bottom-alpha-ink", action="store_true",
                    help="bottom logo is light-on-transparent: print opaque pixels black")
    ap.add_argument("--top-level", type=int, default=140,
                    help="black/white cutoff for the top logo (higher = darker)")
    ap.add_argument("--bottom-level", type=int, default=140,
                    help="black/white cutoff for the bottom logo (higher = darker)")
    ap.add_argument("--bottom-scale", type=float, default=1.0,
                    help="bottom logo height relative to the top logo (0.5 = half)")
    ap.add_argument("--preview", metavar="PNG", help="save instead of printing")
    ap.add_argument("--delay", type=float, default=0.05,
                    help="seconds to pause between blocks (raise if the printer stalls)")

    args = ap.parse_args()

    top = logo_block(args.top, args.top_alpha_ink, args.top_level)
    page = stack([
        top,
        adas_block(load_frame(args.frame)),
        logo_block(args.bottom, args.bottom_alpha_ink, args.bottom_level,
                   height=max(1, round(top.height * args.bottom_scale))),
    ])
    if args.preview:
        page.save(args.preview)
    else:
        send(page, args.delay)
