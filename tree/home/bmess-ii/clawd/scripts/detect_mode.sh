#!/bin/bash
# Site - DETECT MODE
# All cameras: record on motion + alerts ON (standby/overnight mode)
echo "=== Site - DETECT MODE ==="
sudo python3 /home/bmesecurity/.openclaw/workspace/scripts/sale_mode.py detect
