# PhAUTObooth — automotive camera photobooth kiosk

![Logo](./images/logo.png)

This project is a photobooth like system for Car Hacking event, using a Delphi based ADAS camera that has been patched to provide access to its internal NOR Flash memory.

It was first used for the Car Hacking Village during Hardwear.io Netherland 2026.

Through the CAN bus the script trigger the recording of an event, then retrieve one image from the NOR Flash memory using the UDS protocol.

A Raspberry Pi with a 480x320 touchscreen display provides the user interface to take picture, preview and print it.

The printing is done using an EM5820 thermal printer, connected via USB to the Raspberry Pi.

If the reverse-engineering of the ECU and the patchong was done the old way, yes the Python scripts in this repository are quite vibecoded.

![Logo](./images/output.jpg)

## Overview

The main script is `phautobooth.py`, which provides a graphical interface, allowing the user to take, preview and print pictures made by the ADAS camera. 

This script calls `dump_s25fl256.py` to perform the UDS requests to get the 80x43px image present in the event data recorder.

Script `adas_print.py` is used to print the image with a customizable header/footer on a thermal printer, allowing quick adaptation for different events where the system will be used.

## Setup

The camera ECU provides a 500Kpbs CAN interface to receive the event trigger and for the UDS support. It is powered using a 12V 2A power supply.

The Raspberry Pi has a SocketCAN compatible CAN adapter to interact with the camera.

### Python dependencies

The following Python3 modules are required:

- Scapy
- Numpy
- PIL
- TKinter

```
sudo apt update
sudo apt install -y python3-tk python3-pil python3-scapy python3-numpy 
```

## Event recording

To record an event, a payload of `FF FF FF FF` should be sent using Arbitration Identifier `0x04C`. When received, the camera take 5 pictures with a 1 second interval.

## Event retrieval

To retrieve the event, development left functions where patched on the Automotive MCU to be able to read the full address range of the NOR Flash. 

The script requests a UDS Diagnostic Session for a Programming Session then, after passing a valid Security Access with hardcoded keys (yes...), it uses the Request Upload service.

## Test mode

### No CAN/thermal printer available

Edit `config.ini`:

```ini
[display]
demo_mode = true
```

Run `python3 ./phautobooth.py`. It generates a synthetic preview and, when PRINT is pressed, creates `logs/demo_print.png` instead of sending anything to `/dev/usb/lp0`. 

Switch demo_mode back to false for the actual event.

### Printer testing only

A copy of the provided `adas_test.hex` is included as `demo.hex` (80×43 grayscale, 3440 bytes encoded as 6880 hex digits). Run:

```bash
python3 phautobooth.py --test
```

Press **TAKE A PICTURE** to display `demo.hex` immediately, without sending `04C#FFFFFFFFFFFF`, waiting five seconds, or invoking `dump_s25fl256.py`. The image is saved to `captures/` as normal, and pressing **PRINT** sends it to the **real USB printer** using `adas_print.py` and all `[printer]` configuration options. `camera.test_image = demo.hex` can point to another 80×43 image in text hex or raw binary format.

**Important:** `[display] demo_mode = true` is the older no-hardware mode and generates a PNG print preview rather than using the physical printer. Keep `demo_mode = false` for the normal `--test` workflow.