#!/usr/bin/env python3
"""PhAUTObooth: 480x320 touchscreen kiosk for a CAN ADAS camera and USB printer."""
import argparse
import configparser
import logging
import re
import shlex
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
import tkinter as tk
from PIL import Image, ImageOps, ImageTk, ImageDraw

BASE = Path(__file__).resolve().parent
BG, PANEL, WHITE, MUTED, ACCENT = '#101c30', '#1d3150', '#ffffff', '#b3c8df', '#ed7841'
SRC_W, SRC_H = 80, 43  # Both supplied scripts agree on 80x43 (3440 bytes).


def settings():
    c = configparser.ConfigParser(interpolation=None)
    if not c.read(BASE / 'config.ini'):
        raise RuntimeError(f'Missing {BASE / "config.ini"}')
    return c


def path(value):
    p = Path(value).expanduser()
    return p if p.is_absolute() else BASE / p


def extract_raw(output):
    """Extract exactly one image line from dumper's verbose stdout."""
    matches = [s.strip() for s in output.splitlines()
               if len(s.strip()) == SRC_W * SRC_H * 2 and re.fullmatch(r'[0-9a-fA-F]+', s.strip())]
    if len(matches) != 1:
        raise ValueError(f'Expected one {SRC_W}x{SRC_H} raw image ({SRC_W*SRC_H} bytes); found {len(matches)}')
    return bytes.fromhex(matches[0])


class Booth:
    def __init__(self, test_mode=False):
        self.test_mode = test_mode
        self.cfg = settings()
        (BASE / 'logs').mkdir(exist_ok=True)
        logging.basicConfig(filename=BASE / 'logs' / 'phautobooth.log', level=logging.INFO,
                            format='%(asctime)s %(levelname)s %(message)s')
        self.root = tk.Tk()
        self.root.title('PhAUTObooth')
        self.root.configure(bg=BG)
        self.root.attributes('-fullscreen', True)
        self.root.bind('<Escape>', lambda e: self.exit_if_enabled())
        self.root.bind('<Control-Shift-q>', lambda e: self.root.destroy())
        self.root.bind('<Configure>', self.on_resize)
        self.container = tk.Frame(self.root, bg=BG)
        self.container.pack(fill='both', expand=True)
        self.image_refs = []
        self.current = 'init'
        self.generation = 0
        self.preview_timer = None
        self.countdown_timer = None
        self.countdown_value = 0
        self.countdown_label = None
        self.pending_capture = None
        self.last_frame = None
        self.frame_file = None
        self.canvas_img = None
        self.show_welcome()

    def exit_if_enabled(self):
        if self.cfg.getboolean('display', 'escape_exits', fallback=False):
            self.root.destroy()

    def on_resize(self, event):
        if event.widget == self.root and self.current == 'preview' and self.last_frame:
            # Deliberately don't rebuild on arbitrary window configuration events.
            pass

    def clear(self, screen):
        self.generation += 1
        self.current = screen
        if self.preview_timer is not None:
            self.root.after_cancel(self.preview_timer)
            self.preview_timer = None
        if self.countdown_timer is not None:
            self.root.after_cancel(self.countdown_timer)
            self.countdown_timer = None
        self.pending_capture = None
        self.countdown_label = None
        for child in self.container.winfo_children():
            child.destroy()
        self.image_refs.clear()
        self.cfg = settings()  # Event text and logos can change without restarting.
        return self.generation

    def label(self, parent, text, size=13, color=WHITE, bold=False, **kwargs):
        return tk.Label(parent, text=text, fg=color, bg=kwargs.pop('bg', BG),
                        font=('DejaVu Sans', size, 'bold' if bold else 'normal'), **kwargs)

    def button(self, parent, text, command, primary=True, width=15):
        return tk.Button(parent, text=text, command=command, width=width, height=1,
                         font=('DejaVu Sans', 13, 'bold'), fg=WHITE if primary else WHITE,
                         bg=ACCENT if primary else PANEL, activebackground='#ff965d' if primary else '#36547b',
                         activeforeground=WHITE, relief='flat', bd=0, padx=10, pady=9,
                         cursor='hand2', highlightthickness=0)

    def logo(self, parent, filename, size):
        p = path(filename)
        if not p.exists():
            self.label(parent, p.stem, 11, MUTED).pack(side='left', padx=8)
            return
        img = Image.open(p).convert('RGBA')
        background = Image.new('RGBA', img.size, 'white')
        background.alpha_composite(img)
        img = ImageOps.contain(background.convert('RGB'), size, Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        self.image_refs.append(photo)
        tk.Label(parent, image=photo, bg=WHITE, borderwidth=0).pack(side='left', padx=12)

    def show_welcome(self):
        self.clear('welcome')
        self.label(self.container, self.cfg.get('event', 'name'), 21, WHITE, True).pack(pady=(12, 1))
        self.label(self.container, self.cfg.get('event', 'subtitle'), 12, MUTED).pack(pady=(0, 8))
        logos = tk.Frame(self.container, bg=WHITE, height=109)
        logos.pack(fill='x', padx=22)
        middle = tk.Frame(logos, bg=WHITE)
        middle.pack(expand=True)
        self.logo(middle, self.cfg.get('event', 'logo_left'), (158, 95))
        self.logo(middle, self.cfg.get('event', 'logo_right'), (95, 95))
        self.label(self.container, self.cfg.get('event', 'brand'), 13, WHITE, True).pack(pady=(9, 7))
        self.button(self.container, 'TAKE A PICTURE', self.start_capture, True, 21).pack()

    def show_busy(self, title, detail=''):
        self.clear('busy')
        self.label(self.container, title, 25, WHITE, True).pack(pady=(79, 14))
        self.label(self.container, detail, 12, MUTED).pack()
        self.label(self.container, '●  ●  ●', 25, ACCENT).pack(pady=20)

    def start_capture(self):
        self.show_busy('Capturing', 'Please look at the camera')
        token = self.generation
        self.countdown_value = 10
        self.countdown_label = self.label(self.container, '10', 44, ACCENT, True)
        self.countdown_label.pack(pady=(0, 5))
        self.countdown_timer = self.root.after(1000, lambda: self.countdown_tick(token))
        threading.Thread(target=self.capture_worker, args=(token,), daemon=True).start()

    def countdown_tick(self, token):
        self.countdown_timer = None
        if token != self.generation or self.current != 'busy':
            return
        self.countdown_value = max(0, self.countdown_value - 1)
        self.countdown_label.config(text=str(self.countdown_value))
        if self.countdown_value > 0:
            self.countdown_timer = self.root.after(1000, lambda: self.countdown_tick(token))
        elif self.pending_capture is not None:
            raw, filename = self.pending_capture
            self.finish_capture(token, raw, filename)

    def run(self, args, timeout, stdin=None):
        logging.info('Running %r', args)
        result = subprocess.run(args, input=stdin, text=True, capture_output=True,
                                cwd=BASE, timeout=timeout, check=False)
        logging.info('Return code %s\nstdout tail: %s\nstderr tail: %s',
                     result.returncode, result.stdout[-10000:], result.stderr[-4000:])
        if result.returncode:
            raise RuntimeError(f'{Path(args[0]).name} exited {result.returncode}: '
                               f'{(result.stderr or result.stdout)[-450:]}')
        return result.stdout

    def capture_worker(self, token):
        try:
            camera = self.cfg['camera']
            event = self.cfg['event']
            if self.test_mode:
                # Offline camera test: read image bytes from demo.hex; retain real printing.
                demo_file = path(self.cfg.get('camera', 'test_image', fallback='demo.hex'))
                source = demo_file.read_bytes()
                try:
                    raw = bytes.fromhex(source.decode('ascii'))
                except (UnicodeDecodeError, ValueError):
                    raw = source
                if len(raw) != SRC_W * SRC_H:
                    raise ValueError(
                        f'Invalid test image {demo_file}: expected {SRC_W * SRC_H} bytes '
                        f'(or {SRC_W * SRC_H * 2} hex digits), got {len(raw)} bytes')
            elif self.cfg.getboolean('display', 'demo_mode', fallback=False):
                # Deterministic, recognizable grayscale test pattern.
                img = Image.new('L', (SRC_W, SRC_H))
                pixels = img.load()
                for y in range(SRC_H):
                    for x in range(SRC_W):
                        pixels[x, y] = int(60 + 125*x/(SRC_W-1) + 45*y/(SRC_H-1))
                draw = ImageDraw.Draw(img)
                draw.ellipse((29, 8, 50, 30), outline=0, width=2)
                draw.arc((25, 16, 54, 39), 20, 160, fill=0, width=2)
                raw = img.tobytes()
            else:
                self.run([camera.get('cansend', 'cansend'), camera.get('interface', 'can0'),
                          camera.get('trigger', '04C#FFFFFFFFFFFF')], 10)
                import time
                time.sleep(camera.getfloat('wait_seconds', fallback=5))
                cmd = [sys.executable, str(path(camera.get('capture_script', 'dump_s25fl256.py'))),
                       '--edr', '--raw'] + shlex.split(camera.get('extra_args', fallback=''))
                # The uploaded dumper ends with input(). Send newline to let it finish.
                output = self.run(cmd, camera.getint('timeout_seconds', fallback=90), stdin='\n')
                raw = extract_raw(output)
            stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
            output_dir = BASE / 'captures'
            output_dir.mkdir(exist_ok=True)
            if event.get('save_captures',False) is False:
                filename = output_dir / 'buffer.hex'
            else:
                filename = output_dir / f'adas_{stamp}.hex'
            filename.write_text(raw.hex() + '\n', encoding='ascii')
            self.root.after(0, lambda: self.capture_done(token, raw, filename))
        except Exception as exc:
            logging.exception('Capture failed')
            self.root.after(0, lambda msg=str(exc): self.show_error(token, 'Capture failed', msg))

    def capture_done(self, token, raw, filename):
        if token != self.generation:
            return
        # Keep Capturing visible until the full 10 -> 0 countdown finishes.
        if self.countdown_value > 0:
            self.pending_capture = (raw, filename)
            return
        self.finish_capture(token, raw, filename)

    def finish_capture(self, token, raw, filename):
        if token != self.generation:
            return
        self.last_frame = raw
        self.frame_file = filename
        self.show_preview()

    def show_preview(self):
        self.clear('preview')
        self.label(self.container, 'YOUR ADAS PORTRAIT', 16, WHITE, True).pack(pady=(10, 5))
        img = Image.frombytes('L', (SRC_W, SRC_H), self.last_frame)
        # Same 180° orientation as adas_print.py, but smooth preview scaling.
        if self.cfg.getboolean('display', 'rotate_preview_180', fallback=True):
            img = img.rotate(180)
        img = ImageOps.autocontrast(img, cutoff=1)
        img.thumbnail((390, 194), Image.Resampling.NEAREST)
        img = ImageOps.contain(img, (344, 182), Image.Resampling.NEAREST)
        photo = ImageTk.PhotoImage(img)
        self.image_refs.append(photo)
        self.canvas_img = tk.Label(self.container, image=photo, bg=PANEL)
        self.canvas_img.pack(pady=(0, 7))
        buttons = tk.Frame(self.container, bg=BG)
        buttons.pack(pady=(0, 3))
        self.button(buttons, 'RETAKE', self.start_capture, False, 10).pack(side='left', padx=9)
        self.button(buttons, 'PRINT', self.start_print, True, 10).pack(side='left', padx=9)
        self.button(self.container, 'BACK TO HOME', self.show_welcome, True, 19).pack()
        delay = self.cfg.getint('display', 'preview_timeout_seconds', fallback=20)
        self.preview_timer = self.root.after(delay * 1000, self.show_welcome)

    def start_print(self):
        if self.frame_file is None:
            return
        filename = self.frame_file
        self.show_busy('Printing in progress', 'Your souvenir is on its way!')
        token = self.generation
        threading.Thread(target=self.print_worker, args=(token, filename), daemon=True).start()

    def print_worker(self, token, filename):
        try:
            p = self.cfg['printer']
            args = shlex.split(p.get('command_prefix', fallback='')) + [
                sys.executable, str(path(p.get('print_script', 'adas_print.py'))), str(filename),
                '--top', str(path(p.get('top_logo', 'assets/chv.png'))),
                '--bottom', str(path(p.get('bottom_logo', 'assets/hwio.png'))),
                '--wordmark', str(path(p.get('wordmark', ''))),
                '--bottom-level', p.get('bottom_level', '184'),
                '--bottom-scale', p.get('bottom_scale', '0.7'),
                '--top-level', p.get('top_level', '140'),
                '--delay', p.get('delay', '0.05')
            ]
            if p.getboolean('top_alpha_ink', fallback=False):
                args.append('--top-alpha-ink')
            if p.getboolean('bottom_alpha_ink', fallback=False):
                args.append('--bottom-alpha-ink')
            if self.cfg.getboolean('display', 'demo_mode', fallback=False):
                args += ['--preview', str(BASE / 'logs' / 'demo_print.png')]
            self.run(args, p.getint('timeout_seconds', fallback=120))
            self.root.after(0, lambda: self.print_done(token))
        except Exception as exc:
            logging.exception('Printing failed')
            self.root.after(0, lambda msg=str(exc): self.show_error(token, 'Printing failed', msg))

    def print_done(self, token):
        if token != self.generation:
            return
        self.label(self.container, 'Print sent successfully', 12, MUTED).pack(pady=2)
        self.root.after(self.cfg.getint('display', 'print_return_seconds', fallback=20) * 1000,
                        lambda: self.show_welcome() if token == self.generation else None)

    def show_error(self, token, title, detail):
        if token != self.generation:
            return
        self.clear('error')
        self.label(self.container, title, 22, ACCENT, True).pack(pady=(40, 13))
        self.label(self.container, detail[:230], 10, WHITE, wraplength=440,
                   justify='center').pack(padx=15, pady=(0, 23))
        self.button(self.container, 'BACK TO HOME', self.show_welcome, True, 19).pack()
        self.root.after(20000, lambda: self.show_welcome() if self.current == 'error' else None)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='PhAUTObooth touchscreen photobooth')
    parser.add_argument('--test', action='store_true',
                        help='Skip CAN and camera dump; use camera.test_image (demo.hex) instead. Printing remains enabled.')
    args = parser.parse_args()
    try:
        app = Booth(test_mode=args.test)
        app.root.mainloop()
    except Exception as exc:
        print(f'PhAUTObooth: {exc}', file=sys.stderr)
        raise
