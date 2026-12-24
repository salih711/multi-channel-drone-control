#!/bin/bash
# ============================================================
# سكربت تشغيل سريع لـ ArduPilot SITL بكل الإعدادات جاهزة
# ============================================================
# يشغّل SITL ويرسل مجموعة أوامر أولية تلقائياً عبر MAVProxy:
#   - تعطيل تأخير الفصل التلقائي (DISARM_DELAY)
#   - إضافة قناة إخراج لويندوز (غيّر العنوان لو تغيّر IP)
#   - ضبط FS_THR_ENABLE و FS_OPTIONS
#
# ملاحظة: لازم تغيّر WINDOWS_IP لو تغيّر عنوان WSL
# (تأكد منه بأمر: ip route | grep default)
# ============================================================

WINDOWS_IP="172.20.192.1"   # <-- عدّل هذا لو تغيّر
OUTPUT_PORT="14560"

cd ~/ardupilot || { echo "مجلد ardupilot غير موجود"; exit 1; }

echo "[*] تشغيل SITL مع أوامر أولية تلقائية..."

sim_vehicle.py -v ArduCopter --console --map \
  --cmd="output add ${WINDOWS_IP}:${OUTPUT_PORT}; param set DISARM_DELAY 0; param set FS_THR_ENABLE 0; param set FS_OPTIONS 4"
