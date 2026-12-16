#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dump_s25fl256.py

Authorized firmware-extraction tool for the Delphi front-camera ECU
(Renesas RH850/F1x, "code_flash.bin" firmware). Dumps the full 32 MiB external
Spansion/Cypress S25FL256 (256 Mbit) SPI-NOR flash by driving the ECU's own
bootloader UDS services over CAN/ISO-TP.

Requires: scapy >= 2.5  (python-can backend or SocketCAN).
  pip install scapy
"""

import argparse
import hashlib
import hmac
import sys

import numpy as np
import matplotlib.pyplot as plt

from scapy.all import *
load_layer("can")
load_contrib("cansocket")
load_contrib("isotp")
load_contrib("automotive.uds")

# ---- constants recovered from the firmware ----
KEY_SECRET = b"DELPHIIPMA01"        # Hardcoded key, part 1
KEY_SALT   = b"JaKe"                # Hardcoded key, part 2
ALIAS_BASE = 0xB0000000             # UDS alias -> external NOR offset 0


SOCKET = None

def compute_key(seed: bytes) -> bytes:
    """key = HMAC-SHA1(key='DELPHIIPMA01', msg = seed(16B) || 'JaKe')[:18]"""
    if len(seed) != 16:
        raise ValueError("seed must be 16 bytes, got %d" % len(seed))
    return hmac.new(KEY_SECRET, seed + KEY_SALT, hashlib.sha1).digest()[:18]

def quit(txt: str):
    print(txt)
    SOCKET.close()
    sys.exit()

def draw(data: bytearray, width: int, ax: plt.Axes) -> None:
  n = len(data)
  # Pad with zeros if data doesn't fill the last row
  remainder = n % width
  padded = data if remainder == 0 else data + bytearray(width - remainder)
  arr = np.frombuffer(padded, dtype=np.uint8).reshape(-1, width)[::-1,::-1]
  ax.clear()
  ax.imshow(arr, cmap="gray", vmin=0, vmax=255, interpolation="nearest",
            aspect="equal")
  ax.set_title(f"Grayscale image  —  {width} px wide · {arr.shape[0]} rows "
                f"· {n} pixels", fontsize=11)
  ax.axis("off")

def main():
    global SOCKET

    ap = argparse.ArgumentParser(
        description="Dump the external S25FL256 NOR of the Delphi ADAS camera "
                    "via bootloader UDS RequestUpload (authorized RE use only).")
    
    ap.add_argument("-i", "--iface", default="can0", help="CAN interface (default can0)")

    ap.add_argument("--tx-id", type=lambda x: int(x, 0), default=0x706,
                    help="tester->ECU request CAN ID (default 0x764)")
    ap.add_argument("--rx-id", type=lambda x: int(x, 0), default=0x70E,
                    help="ECU->tester response CAN ID (default 0x76C)")
    ap.add_argument("--base", type=lambda x: int(x, 0), default=ALIAS_BASE,
                    help="UDS alias base for NOR (default 0x00000000)")
    
    ap.add_argument("--timeout", type=float, default=5.0, help="per-request timeout (s)")

    ap.add_argument("--edr", action="store_true", help="Extract EDR images")
    ap.add_argument("--raw", action="store_true", help="Return RAW data for the image")
    ap.add_argument("-v", "--verbose", action="store_true", help="log every PDU")
    args = ap.parse_args()


    SOCKET = ISOTPSocket(args.iface, tx_id=args.tx_id, rx_id=args.rx_id, basecls=UDS, padding=True)

    print("[*] Requesting Diagnostic Session 0x02")
    pkt = SOCKET.sr1(UDS()/UDS_DSC(diagnosticSessionType=0x02), verbose=False)
    if pkt is None or not UDS_DSCPR in pkt:
        quit("Unable to open session 0x02")

    time.sleep(0.01)
    print("[*] Requesting seed")
    pkt = SOCKET.sr1(UDS()/UDS_SA(securityAccessType = 0x01), verbose=False)
    if pkt is None or not UDS_SAPR in pkt:
        quit("Unable to get seed")

    print(f"    - Received seed: {pkt.securitySeed.hex()}")
    
    key  = compute_key(pkt.securitySeed)
    print(f"[*] Sending key {key.hex()}")
    pkt = SOCKET.sr1(UDS()/UDS_SA(securityAccessType = 0x02, securityKey=key), verbose=False)
    if pkt is None or not UDS_SAPR in pkt:
        pkt.show()
        quit(f"Invalid key")
    
    print(f"    - Security Access granted")
    
    print(f"[*] Sending Routine Control 0x0301")
    
    pkt  = SOCKET.sr1(UDS()/UDS_RC(routineIdentifier=0x0301, routineControlType=0x01)/Raw(b'\x44' + b'\x00'*3), verbose=False)
    if pkt is None or not UDS_RCPR in pkt:
      pkt.show()

    if args.edr is True:
      #blocks = [0x1d702C0,0x1d71660, 0x1d72A00, 0x1d73da0, 0x1d75140, 0x1D764E0, 0x1D77880]
      blocks = [0x1d702C0]
      for b_ in blocks:
        pkt = SOCKET.sr1(UDS()/UDS_RU(memorySizeLen=4, memoryAddressLen=4, memoryAddress4 = args.base + b_, memorySize4=4094), verbose=False)
        if pkt is None or not UDS_RUPR in pkt:
          pkt.show()
          quit(f"Request Upload refused for addr {hex(args.base + b_)}")
        pkt = SOCKET.sr1(UDS()/UDS_TD(blockSequenceCounter=1), verbose=False)
        if pkt is not None and UDS_TDPR in pkt:
          data = pkt.transferResponseParameterRecord
        pkt = SOCKET.sr1(UDS()/UDS_RTE(), verbose=False)
        data = data[84:3440+84]
        n = len(data)
        if args.raw is True:
          print(data.hex())
        else:
          plt.ion()                          # interactive mode: non-blocking show
          fig, ax = plt.subplots(figsize=(7, 5))
          fig.tight_layout(pad=2)
          # Draw with a sensible default on startup
          default_w = min(80, n)
          draw(data, default_w, ax)
          fig.canvas.draw()
          plt.pause(0.01)
      input()
    quit("Finished")

if __name__ == "__main__":
    sys.exit(main())