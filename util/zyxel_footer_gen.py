#!/usr/bin/env python3
"""
zyxel_footer_gen.py

Builds the 1024-byte Zyxel firmware footer used on ARM/Broadcom BCM63138-class
devices (confirmed on VMG4005-B60A / VMG4005-B50A) and appends it to a JFFS2
rootfs image to produce a flashable/upload-able firmware file.

Reverse-engineered from:
  - libzcfg_be_so.c  -> zyxelChecksum()          (the checksum algorithm)
  - zcmd.c           -> zcmdValidateImage()      (what the router actually checks)
  - Live "zycli sys atsh" output + real firmware samples (field offsets/values)

FOOTER LAYOUT (1024 bytes, all multi-byte numeric fields little-endian
unless noted):

  0x000 - 0x003   Whole-image CRC   = ~zlib.crc32(jffs2_body) & 0xFFFFFFFF, LE
                  ("JAMCRC": standard CRC-32 poly, but WITHOUT the final XOR
                  that zlib.crc32() applies -- i.e. bitwise complement of it)
  0x004 - 0x007   Constant tag      = 32 57 00 00   (same on every sample seen)
  0x008 - 0x00B   Filesystem tag    = 38 31 06 00   (JFFS2 devices)
                  NOTE: on a UBI-based device (e.g. DM4200-B0) this was
                  observed as 58 31 06 00 instead -- only the low byte
                  differs (0x38 vs 0x58). UBI images are NOT built by this
                  script; see build_ubi_footer_stub() below if you need it.
  0x00C - 0x00F   Header format ver = 03 00 00 00   (same on every sample seen)
  0x014 - 0x033   Device name       ASCII, NUL-padded, up to 32 bytes
                  e.g. "VMG4005-B60A"
  0x034 - 0x051   Firmware version  ASCII, NUL-padded, up to 30 bytes
                  e.g. "V5.17(ABQA.3.1)C0"
  0x052 - 0x055   Device/Model ID   4 raw bytes, e.g. 04 05 0f 0e
  0x07A - 0x07B   Kernel checksum   zyxelChecksum(kernel_file), LE u16
                  -- verified against live "zycli sys atsh" output
  0x07E - 0x07F   RootFS checksum   zyxelChecksum(rootfs), LE u16
                  *** STILL UNRESOLVED -- see note in build_footer() ***
                  left as 0x0000 unless you pass --rootfs-checksum
  0x082 - 0x09F   Firmware version  same string repeated (mirror of 0x034)
  0x3FE - 0x3FF   Header checksum   zyxelChecksum(footer[0:1022]), LE u16
                  -- this is the ONLY field zcmdValidateImage() actually
                  enforces at upgrade time, together with the JFFS2/UBI
                  magic check on the first 2 bytes of the whole file.

Everything not listed above is zero-filled padding (as observed in every
real sample collected so far).
"""

import argparse
import struct
import sys
import zlib
from pathlib import Path

FOOTER_SIZE = 1024

OFF_IMAGE_CRC = 0x000
OFF_CONST_TAG = 0x004
OFF_FS_TAG = 0x008
OFF_FMT_VER = 0x00C
OFF_DEVICE_NAME = 0x014
DEVICE_NAME_LEN = 32       # 0x014 - 0x033
OFF_FW_VERSION = 0x034
FW_VERSION_LEN = 30        # 0x034 - 0x051
OFF_DEVICE_ID = 0x052
OFF_KERNEL_CKSUM = 0x07A
OFF_ROOTFS_CKSUM = 0x07E
OFF_FW_VERSION_2 = 0x082   # mirror of OFF_FW_VERSION
OFF_HEADER_CKSUM = 0x3FE

CONST_TAG = bytes.fromhex("32570000")
FMT_VERSION = bytes.fromhex("03000000")
FS_TAG_JFFS2 = bytes.fromhex("38310600")
FS_TAG_UBI = bytes.fromhex("58310600")  # observed only, not built by this script


def zyxel_checksum(data: bytes) -> int:
    """
    Byte-for-byte port of zyxelChecksum() from libzcfg_be_so.c:

        int zyxelChecksum(unsigned char *a1, int a2) {
            int v3 = 0;
            for (unsigned char *v2 = a1; a2 > v2 - a1; v2++)
                v3 += *v2;
            return (unsigned __int16)(v3 + HIWORD(v3));
        }

    v3 is a 32-bit signed int in the original, so for inputs large enough
    that the running sum could exceed 2^32 we must wrap to 32 bits before
    folding -- plain Python integers don't overflow, so we do it explicitly
    to stay bit-for-bit identical to the ARM binary.
    """
    s = sum(data) & 0xFFFFFFFF
    return (s + (s >> 16)) & 0xFFFF


def jamcrc(data: bytes) -> int:
    """CRC-32 (zlib/PKZIP polynomial) WITHOUT the standard final XOR."""
    return (~zlib.crc32(data)) & 0xFFFFFFFF


def _packed_string(s: str, length: int, field_name: str) -> bytes:
    b = s.encode("ascii")
    if len(b) >= length:
        raise ValueError(
            f"{field_name} '{s}' is {len(b)} bytes, must be < {length} "
            f"bytes to leave room for the NUL terminator"
        )
    return b.ljust(length, b"\x00")


def build_footer(
    jffs2_body: bytes,
    kernel_bytes: bytes,
    device_name: str,
    firmware_version: str,
    device_id: bytes,
    rootfs_checksum: int = 0,
) -> bytes:
    if len(device_id) != 4:
        raise ValueError("device_id must be exactly 4 bytes")

    footer = bytearray(FOOTER_SIZE)

    footer[OFF_CONST_TAG:OFF_CONST_TAG + 4] = CONST_TAG
    footer[OFF_FS_TAG:OFF_FS_TAG + 4] = FS_TAG_JFFS2
    footer[OFF_FMT_VER:OFF_FMT_VER + 4] = FMT_VERSION

    footer[OFF_DEVICE_NAME:OFF_DEVICE_NAME + DEVICE_NAME_LEN] = _packed_string(
        device_name, DEVICE_NAME_LEN, "device_name"
    )

    fw_ver_packed = _packed_string(firmware_version, FW_VERSION_LEN, "firmware_version")
    footer[OFF_FW_VERSION:OFF_FW_VERSION + FW_VERSION_LEN] = fw_ver_packed
    footer[OFF_FW_VERSION_2:OFF_FW_VERSION_2 + FW_VERSION_LEN] = fw_ver_packed

    footer[OFF_DEVICE_ID:OFF_DEVICE_ID + 4] = device_id

    kernel_cksum = zyxel_checksum(kernel_bytes)
    footer[OFF_KERNEL_CKSUM:OFF_KERNEL_CKSUM + 2] = struct.pack("<H", kernel_cksum)

    # --- RootFS checksum: UNRESOLVED ---
    # zyxelChecksum() clearly isn't run over any contiguous byte range of the
    # shipped JFFS2 image (confirmed by exhaustive prefix/suffix search), and
    # zcmdReqFirmwareUpgrade() never actually compares this field against
    # anything computed from the image -- it's logged, not enforced, in the
    # upgrade path we've inspected so far. Left at 0 (or your supplied guess)
    # until we pin down the real source range/order.
    footer[OFF_ROOTFS_CKSUM:OFF_ROOTFS_CKSUM + 2] = struct.pack("<H", rootfs_checksum & 0xFFFF)

    # Whole-image CRC: covers the JFFS2 body, not the footer itself.
    # MUST be written before the header checksum below, since the header
    # checksum's range (bytes 0-1021) includes these 4 bytes.
    image_crc = jamcrc(jffs2_body)
    footer[OFF_IMAGE_CRC:OFF_IMAGE_CRC + 4] = struct.pack("<I", image_crc)

    # Header checksum: covers the footer built so far, MUST be computed
    # LAST, after every other field (including the image CRC) is in place.
    header_cksum = zyxel_checksum(bytes(footer[:1022]))
    footer[OFF_HEADER_CKSUM:OFF_HEADER_CKSUM + 2] = struct.pack("<H", header_cksum)

    return bytes(footer)


def build_ubi_footer_stub(*_args, **_kwargs):
    raise NotImplementedError(
        "UBI-based devices (e.g. DM4200-B0) use FS tag 58 31 06 00 instead "
        "of 38 31 06 00 at offset 0x008, and likely checksum UBI volumes "
        "rather than a raw JFFS2 body -- not reverse-engineered/implemented "
        "yet. This stub exists as a placeholder."
    )


def main():
    ap = argparse.ArgumentParser(
        description="Build a Zyxel ARM firmware footer and append it to a JFFS2 image."
    )
    ap.add_argument("--jffs2", required=True, type=Path, help="Path to the JFFS2 rootfs image")
    ap.add_argument("--kernel", required=True, type=Path, help="Path to the raw kernel file (e.g. vmlinux.lz)")
    ap.add_argument("--model", required=True, help="Device name, e.g. VMG4005-B60A")
    ap.add_argument("--version", required=True, help="Firmware version string, e.g. V5.17(ABQA.3.1)C0")
    ap.add_argument("--device-id", required=True, help="4-byte device/model ID as hex, e.g. 04050f0e")
    ap.add_argument(
        "--rootfs-checksum",
        default="0000",
        help="4-hex-digit rootfs checksum to embed (default 0000, still unresolved -- see script docstring)",
    )
    ap.add_argument("--output", required=True, type=Path, help="Path to write the final firmware (jffs2 + footer)")
    ap.add_argument(
        "--footer-only",
        action="store_true",
        help="Write only the 1024-byte footer to --output instead of jffs2+footer",
    )
    args = ap.parse_args()

    device_id = bytes.fromhex(args.device_id)
    if len(device_id) != 4:
        sys.exit("--device-id must decode to exactly 4 bytes")

    rootfs_checksum = int(args.rootfs_checksum, 16)

    jffs2_body = args.jffs2.read_bytes()
    kernel_bytes = args.kernel.read_bytes()

    footer = build_footer(
        jffs2_body=jffs2_body,
        kernel_bytes=kernel_bytes,
        device_name=args.model,
        firmware_version=args.version,
        device_id=device_id,
        rootfs_checksum=rootfs_checksum,
    )

    if args.footer_only:
        args.output.write_bytes(footer)
    else:
        with open(args.output, "wb") as f:
            f.write(jffs2_body)
            f.write(footer)

    print(f"Wrote {args.output} ({args.output.stat().st_size} bytes)")
    print(f"  Image CRC        : {struct.unpack('<I', footer[0:4])[0]:08X}")
    print(f"  Kernel checksum   : {struct.unpack('<H', footer[0x7A:0x7C])[0]:04X}")
    print(f"  RootFS checksum   : {struct.unpack('<H', footer[0x7E:0x80])[0]:04X}  (UNVERIFIED)")
    print(f"  Header checksum   : {struct.unpack('<H', footer[0x3FE:0x400])[0]:04X}")


if __name__ == "__main__":
    main()
