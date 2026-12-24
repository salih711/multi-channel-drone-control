"""
sdr_scanner.py — يمسح نطاقات الترددات بالـRTL-SDR ويحفظ آخر نتيجة لموقع التحكم.

يشتغل كخدمة مستقلة (sdr-scanner.service) عشان ما يعطّل Flask.
تنبيه: القطعة يفتحها برنامج واحد بس. وقف أي سكربت SDR ثاني قبل تشغيل هذا.

المخرجات:
  sdr_latest.json        آخر مسح لكل نطاق (يقرأه Flask)
  sdr_baseline.json      المستوى الأساسي لكل قناة (بعد المعايرة)
  sdr_logs/sweeps_YYYY-MM-DD.csv   ملخص كل مسح (دليل للملصق)

القيم بالـdB نسبية (من rtl_power)، مو dBm معايرة.
"""
import csv
import json
import math
import os
import subprocess
import tempfile
import time
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
OUT_FILE = os.path.join(BASE, 'sdr_latest.json')
BASELINE_FILE = os.path.join(BASE, 'sdr_baseline.json')
BASELINE_REQ = os.path.join(BASE, 'sdr_baseline.request')
LOG_DIR = os.path.join(BASE, 'sdr_logs')

# النطاقات اللي نمسحها. الهوائي يحدد أي نطاق قراءته موثوقة:
# هوائي SiK (915) يناسب نطاق SiK، وهوائي GPS نشط يناسب GPS L1.
BANDS = [
    {"id": "gps", "name": "GPS L1", "start": 1570e6, "end": 1580e6,
     "bin": 100e3, "channel_hz": 1e6, "alert_center": 1575.42e6},
    {"id": "sik", "name": "SiK 915", "start": 902e6, "end": 928e6,
     "bin": 125e3, "channel_hz": 1e6, "alert_center": None},
]

GAIN = 30              # كسب ثابت. لازم يبقى ثابت عشان المقارنة بالمستوى الأساسي تكون صحيحة
INTEGRATION_S = 1      # مدة التجميع لكل مسح
WARN_DB = 3.0          # ارتفاع فوق المستوى الأساسي = مشغول/مشتبه (أصفر)
BUSY_DB = 6.0          # ارتفاع فوق المستوى الأساسي = مشغول بوضوح (أحمر)
BASELINE_SWEEPS = 10   # عدد المسوح اللي نحسب منها المستوى الأساسي
BIAS_TEE = False       # شغّله (True) مع هوائي GPS نشط فقط


def _write_json(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def parse_rtl_power(lines):
    """صيغة rtl_power: date, time, hz_low, hz_high, hz_step, samples, db, db, ..."""
    points = []
    for line in lines:
        parts = [p.strip() for p in line.split(',')]
        if len(parts) < 7:
            continue
        try:
            low, step = float(parts[2]), float(parts[4])
            vals = [float(v) for v in parts[6:]]
        except ValueError:
            continue
        for i, db in enumerate(vals):
            if math.isfinite(db):
                points.append((low + step * (i + 0.5), db))
    points.sort()
    return points


def to_channels(points, band):
    """يجمع النقاط بقنوات (متوسط بالقدرة الخطية، مو متوسط dB)."""
    chans = []
    f = band['start']
    while f < band['end'] - 1:
        hi = min(f + band['channel_hz'], band['end'])
        inside = [db for hz, db in points if f <= hz < hi]
        if inside:
            lin = sum(10 ** (db / 10) for db in inside) / len(inside)
            chans.append({"lo": f / 1e6, "hi": hi / 1e6, "db": round(10 * math.log10(lin), 1),
                          "peak": round(max(inside), 1)})
        else:
            chans.append({"lo": f / 1e6, "hi": hi / 1e6, "db": None, "peak": None})
        f = hi
    return chans


def sweep(band):
    with tempfile.NamedTemporaryFile(suffix='.csv', delete=False) as tf:
        path = tf.name
    cmd = ['rtl_power', '-f', f"{int(band['start'])}:{int(band['end'])}:{int(band['bin'])}",
           '-g', str(GAIN), '-i', str(INTEGRATION_S), '-c', '20%', '-1', path]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        with open(path) as f:
            lines = f.readlines()
        if not lines:
            err = (r.stderr or '').strip().splitlines()
            raise RuntimeError(err[-1] if err else 'rtl_power ما رجّع بيانات')
        return parse_rtl_power(lines)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def classify(chans, base_chans):
    for i, c in enumerate(chans):
        b = base_chans[i]['db'] if base_chans and i < len(base_chans) else None
        if c['db'] is None or b is None:
            c['delta'], c['state'] = None, 'unknown'
            continue
        d = round(c['db'] - b, 1)
        c['delta'] = d
        c['state'] = 'busy' if d >= BUSY_DB else 'warn' if d >= WARN_DB else 'clear'


def log_sweep(band_id, chans, alert):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        path = os.path.join(LOG_DIR, f"sweeps_{datetime.now():%Y-%m-%d}.csv")
        new = not os.path.exists(path)
        vals = [c['db'] for c in chans if c['db'] is not None]
        deltas = [c['delta'] for c in chans if c.get('delta') is not None]
        with open(path, 'a', newline='') as f:
            w = csv.writer(f)
            if new:
                w.writerow(['time', 'band', 'mean_db', 'max_db', 'max_delta_db',
                            'busy_channels', 'warn_channels', 'gain', 'alert'])
            w.writerow([datetime.now().strftime('%Y-%m-%d %H:%M:%S'), band_id,
                        round(sum(vals) / len(vals), 1) if vals else '',
                        max(vals) if vals else '',
                        max(deltas) if deltas else '',
                        sum(c.get('state') == 'busy' for c in chans),
                        sum(c.get('state') == 'warn' for c in chans),
                        GAIN, alert])
    except Exception as e:
        print(f"[SDR Log Error] {e}", flush=True)


def main():
    if BIAS_TEE:
        subprocess.run(['rtl_biast', '-b', '1'], capture_output=True)
    print("[SDR] بدأ المسح", flush=True)
    calib = None   # {"n": int, "sum": {band_id: [linear power per channel]}}
    while True:
        baseline = _read_json(BASELINE_FILE) or {}
        if calib is None and os.path.exists(BASELINE_REQ):
            calib = {"n": 0, "sum": {}}
            print("[SDR] بدأت المعايرة", flush=True)

        result = {"time": time.time(), "gain": GAIN, "bands": [], "error": None,
                  "calibrating": None if calib is None else f"{calib['n']}/{BASELINE_SWEEPS}",
                  "baseline_time": baseline.get('time')}
        try:
            for band in BANDS:
                chans = to_channels(sweep(band), band)
                base = baseline.get('bands', {}).get(band['id'])
                classify(chans, base)
                alert = None
                if band['alert_center'] and base:
                    c0 = band['alert_center'] / 1e6
                    near = [c for c in chans if c['lo'] - 1 <= c0 < c['hi'] + 1 and c.get('delta') is not None]
                    alert = any(c['state'] == 'busy' for c in near)
                if calib is not None:
                    s = calib['sum'].setdefault(band['id'], [0.0] * len(chans))
                    for i, c in enumerate(chans):
                        if c['db'] is not None:
                            s[i] += 10 ** (c['db'] / 10)
                result['bands'].append({"id": band['id'], "name": band['name'],
                                        "start": band['start'] / 1e6, "end": band['end'] / 1e6,
                                        "has_baseline": bool(base), "alert": alert,
                                        "channels": chans})
                log_sweep(band['id'], chans, alert)
        except Exception as e:
            result['error'] = str(e)
            print(f"[SDR Error] {e}", flush=True)
            _write_json(OUT_FILE, result)
            time.sleep(3)
            continue

        if calib is not None:
            calib['n'] += 1
            if calib['n'] >= BASELINE_SWEEPS:
                new_base = {"time": time.time(), "gain": GAIN, "bands": {}}
                for b in result['bands']:
                    s = calib['sum'].get(b['id'], [])
                    new_base['bands'][b['id']] = [
                        {"lo": c['lo'], "hi": c['hi'],
                         "db": round(10 * math.log10(s[i] / calib['n']), 1) if s[i] > 0 else None}
                        for i, c in enumerate(b['channels'])]
                _write_json(BASELINE_FILE, new_base)
                try:
                    os.remove(BASELINE_REQ)
                except OSError:
                    pass
                calib = None
                result['calibrating'] = None
                result['baseline_time'] = new_base['time']
                print("[SDR] انحفظ المستوى الأساسي", flush=True)

        _write_json(OUT_FILE, result)


if __name__ == '__main__':
    main()
