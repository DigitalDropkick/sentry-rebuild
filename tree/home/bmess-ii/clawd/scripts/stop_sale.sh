#!/bin/bash
# Site - STOP SALE
# All cameras: recording OFF, alerts OFF
echo "=== Site - STOP SALE ==="
sudo python3 /home/bmesecurity/.openclaw/workspace/scripts/sale_mode.py stop
