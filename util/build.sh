# For B60A
# Unpack rootfs as root
# vmlinux.lz is inside there too
# B50A should the the same, just need its correct version and device id
# Do NOT repack rootfs with compression enabled, it will brick the device!
python3 zyxel_footer_gen.py \
  --jffs2 rootfs.jffs2 \
  --kernel vmlinux.lz \
  --model VMG4005-B60A \
  --version "V5.17(ABQA.3.1)C0" \
  --device-id 04050f0e \
  --output firmware.bin
