from flask import Flask, render_template, request, jsonify, Response
from pymavlink import mavutil
import threading
import time
import requests

app = Flask(__name__)

companion = mavutil.mavlink_connection("udpout:127.0.0.1:14570")

# [تعديل 6] بدون قيم افتراضية: كل خانة تبقى فاضية لين توصل قيمتها من الـPixhawk
telemetry = {"altitude": None, "battery": None, "mode": None, "armed": None}

# [تعديل] حالة إضافية: آخر heartbeat من الـPixhawk، ردود الأوامر، رسائل الـPixhawk
lock = threading.Lock()
last_hb_time = None
last_acks = {}       # command id -> (result, time)
status_texts = []    # آخر 5 رسائل STATUSTEXT
seen_types = {}      # نوع الرسالة -> آخر وقت وصلت فيه (للتشخيص)

# ===== [تعديل 5] حالة القنوات + سجل الأحداث =====
import os
import csv
import json
from datetime import datetime

RC_SENSOR_BIT = 65536          # MAV_SYS_STATUS_SENSOR_RC_RECEIVER
rc_seen = {"t": None}          # آخر وقت وصلت فيه RC_CHANNELS
events = []                    # آخر 15 حدث للموقع
LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
LOG_FILE = os.path.join(LOG_DIR, 'channel_events.csv')


def _log_event(channel, state):
    """يسجل الحدث بالموقع وبملف CSV. لازم يُستدعى والـlock ماسك."""
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    events.append({"time": ts[11:], "channel": channel, "state": state})
    del events[:-15]
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        new = not os.path.exists(LOG_FILE)
        with open(LOG_FILE, 'a', newline='') as f:
            w = csv.writer(f)
            if new:
                w.writerow(['time', 'channel', 'state', 'armed', 'mode', 'voltage', 'gps_fix', 'gps_sats'])
            w.writerow([ts, channel, state, telemetry.get('armed'), telemetry.get('mode'),
                        telemetry.get('voltage'), telemetry.get('gps_fix'), telemetry.get('gps_sats')])
    except Exception as e:
        print(f"[Log Error] {e}")


def channel_states(now):
    """ok / weak / lost / unknown لكل قناة. لازم يُستدعى والـlock ماسك."""
    # الوصلة بين الـPi والـPixhawk
    link = 'ok' if (last_hb_time and now - last_hb_time < 3) else 'lost'

    # الـRC: نعتمد على تقرير المتحكم (SYS_STATUS)، والاحتياط RC_CHANNELS
    h = telemetry.get('rc_health')
    if link == 'lost':
        rc = 'unknown'
    elif h is True:
        rc = 'ok'
    elif h is False:
        rc = 'lost'
    elif rc_seen['t'] and now - rc_seen['t'] < 3:
        rc = 'ok' if telemetry.get('rc_chancount', 0) > 0 else 'lost'
    else:
        rc = 'unknown'

    # الـGPS: 3 = 3D fix
    gps_age = now - seen_types['GPS_RAW_INT'] if 'GPS_RAW_INT' in seen_types else None
    fix = telemetry.get('gps_fix')
    if link == 'lost' or gps_age is None:
        gps = 'unknown'
    elif gps_age > 3:
        gps = 'lost'
    elif fix is not None and fix >= 3:
        gps = 'ok'
    elif fix == 2:
        gps = 'weak'
    else:
        gps = 'lost'
    return {"link": link, "rc": rc, "gps": gps}


# ===== [تعديل 7] بيانات الـSDR (من sdr_scanner.py) =====
SDR_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sdr_latest.json')
SDR_REQ = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sdr_baseline.request')


def read_sdr():
    try:
        with open(SDR_FILE) as f:
            return json.load(f)
    except Exception:
        return None


def sdr_state(now):
    """ok / alert / nobase / error / stale / off لحالة نطاق GPS بالـSDR."""
    d = read_sdr()
    if not d:
        return 'off'
    if now - d.get('time', 0) > 15:
        return 'stale'
    if d.get('error'):
        return 'error'
    gps = next((b for b in d.get('bands', []) if b.get('id') == 'gps'), None)
    if not gps:
        return 'off'
    if not gps.get('has_baseline'):
        return 'nobase'
    return 'alert' if gps.get('alert') else 'ok'


def event_watcher():
    """يراقب تغيّر حالة القنوات كل نص ثانية ويسجّله."""
    last = {}
    while True:
        try:
            now = time.time()
            rf = sdr_state(now)
            with lock:
                st = channel_states(now)
                st['rf'] = rf
                for k, v in st.items():
                    if last.get(k) != v:
                        if k in last:   # ما نسجل الحالة الأولى عند الإقلاع كحدث
                            _log_event({'link': 'PIXHAWK-LINK', 'rc': 'RC', 'gps': 'GPS', 'rf': 'RF-GPS-BAND'}[k], v)
                        last[k] = v
        except Exception as e:
            print(f"[Watcher Error] {e}")
        time.sleep(0.5)


def read_telemetry():
    global last_hb_time
    while True:
        try:
            msg = companion.recv_match(blocking=True, timeout=0.5)
            if msg is None:
                continue
            t = msg.get_type()
            if t == 'BAD_DATA':
                continue
            now = time.time()
            with lock:
                seen_types[t] = now
                if t == 'GLOBAL_POSITION_INT':
                    telemetry['altitude'] = msg.relative_alt / 1000
                elif t == 'SYS_STATUS':
                    telemetry['battery'] = msg.battery_remaining
                    telemetry['voltage'] = round(msg.voltage_battery / 1000, 2) if msg.voltage_battery != 65535 else None
                    # [تعديل 5] صحة مستقبل الـRC حسب تقرير المتحكم نفسه
                    if msg.onboard_control_sensors_present & RC_SENSOR_BIT:
                        telemetry['rc_health'] = bool(msg.onboard_control_sensors_health & RC_SENSOR_BIT)
                    else:
                        telemetry['rc_health'] = None
                elif t == 'RC_CHANNELS':
                    telemetry['rc_rssi'] = msg.rssi
                    telemetry['rc_chancount'] = msg.chancount
                    telemetry['rc_throttle'] = msg.chan3_raw
                    rc_seen['t'] = now
                elif t == 'HEARTBEAT':
                    # نتجاهل heartbeat أي جهة غير المتحكم
                    if msg.autopilot == mavutil.mavlink.MAV_AUTOPILOT_INVALID:
                        continue
                    telemetry['armed'] = (msg.base_mode & 128) != 0
                    telemetry['mode'] = mavutil.mode_string_v10(msg)   # [تعديل] كان ثابت STABILIZE
                    last_hb_time = now
                elif t == 'ATTITUDE':
                    telemetry['roll'] = round(msg.roll * 57.2958, 1)
                    telemetry['pitch'] = round(msg.pitch * 57.2958, 1)
                elif t == 'GPS_RAW_INT':
                    telemetry['gps_fix'] = msg.fix_type
                    telemetry['gps_sats'] = msg.satellites_visible
                elif t == 'SERVO_OUTPUT_RAW':
                    telemetry['motors'] = [msg.servo1_raw, msg.servo2_raw, msg.servo3_raw, msg.servo4_raw]
                elif t == 'COMMAND_ACK':
                    last_acks[msg.command] = (msg.result, now)
                elif t == 'STATUSTEXT':
                    status_texts.append(msg.text)
                    _log_event('PIXHAWK', msg.text)
                    del status_texts[:-5]
        except Exception as e:
            print(f"[Telemetry Error] {e}")
            time.sleep(0.5)


# [تعديل] heartbeat من Flask كل ثانية عشان الجسر يعرف عنوان Flask ويرجع له البيانات
def send_heartbeat():
    while True:
        try:
            companion.mav.heartbeat_send(mavutil.mavlink.MAV_TYPE_GCS,
                                         mavutil.mavlink.MAV_AUTOPILOT_INVALID, 0, 0, 0)
        except Exception as e:
            print(f"[Heartbeat Error] {e}")
        time.sleep(1)


# [تعديل 2] نطلب من الـPixhawk يرسل البيانات (رقم الرسالة: الفترة بالمايكروثانية)
# نعيد الطلب كل 30 ثانية لأن الـPixhawk ينسى الطلب إذا أعاد التشغيل
STREAMS = {
    1: 1_000_000,    # SYS_STATUS (البطارية)
    24: 1_000_000,   # GPS_RAW_INT
    30: 250_000,     # ATTITUDE (الميل)
    33: 500_000,     # GLOBAL_POSITION_INT (الارتفاع)
    36: 200_000,     # SERVO_OUTPUT_RAW (مخرجات المحركات)
    65: 500_000,     # RC_CHANNELS (حالة الريموت) [تعديل 5]
}

def request_streams():
    while True:
        for msg_id, interval in STREAMS.items():
            try:
                companion.mav.command_long_send(1, 0, 511, 0, msg_id, interval, 0, 0, 0, 0, 0)
            except Exception as e:
                print(f"[Stream Error] {e}")
            time.sleep(0.1)
        time.sleep(30)


# ===== [تعديل 4] تحكم أرضي من الموقع (RC override) — للعرض بمراوح مفكوكة فقط =====
# أرقام القنوات حسب RCMAP الافتراضي في ArduCopter. غير مؤكد إنها نفسها عندك.
RC_ROLL, RC_PITCH, RC_THR, RC_YAW = 1, 2, 3, 4
DEMO_THROTTLE = 1300      # ثروتل ثابت ومنخفض. الموقع ما يقدر يغيّره
ROLL_PITCH_DELTA = 150    # أقصى انحراف للميل: 1350 إلى 1650
YAW_DELTA = 200           # أقصى انحراف للف: 1300 إلى 1700
DEADMAN_S = 0.8           # إذا ما وصل طلب من الموقع خلال هذي المدة، يرجع التحكم للريموت

# r = roll (يمين +)، p = pitch (للخلف +)، y = yaw (يمين +). كلها من -1 إلى 1
ctl = {"r": 0.0, "p": 0.0, "y": 0.0, "last": 0.0, "active": False}


def _clamp(v):
    return max(-1.0, min(1.0, v))


def _rc_override(values):
    # 65535 = تجاهل القناة، 0 = رجّعها للريموت
    ch = [65535] * 8
    for k, v in values.items():
        ch[k - 1] = v
    companion.mav.rc_channels_override_send(1, 0, *ch)


def _is_safe(now):
    return (telemetry.get('armed') is True
            and telemetry.get('mode') == 'STABILIZE'
            and last_hb_time is not None and now - last_hb_time < 3)


def control_loop():
    while True:
        try:
            now = time.time()
            with lock:
                r, p, y = ctl['r'], ctl['p'], ctl['y']
                fresh = now - ctl['last'] < DEADMAN_S
                was_active = ctl['active']
                safe = _is_safe(now)
            if fresh and safe:
                _rc_override({
                    RC_ROLL: 1500 + int(r * ROLL_PITCH_DELTA),
                    RC_PITCH: 1500 + int(p * ROLL_PITCH_DELTA),
                    RC_THR: DEMO_THROTTLE,
                    RC_YAW: 1500 + int(y * YAW_DELTA),
                })
                active = True
            else:
                if was_active:
                    for _ in range(3):
                        _rc_override({RC_ROLL: 0, RC_PITCH: 0, RC_THR: 0, RC_YAW: 0})
                        time.sleep(0.05)
                active = False
            with lock:
                ctl['active'] = active
        except Exception as e:
            print(f"[Control Error] {e}")
        time.sleep(0.1)


def _set_ctl(r, p, y):
    now = time.time()
    with lock:
        ctl.update(r=r, p=p, y=y, last=now)
        safe = _is_safe(now)
        active = ctl['active']
    if not safe:
        return jsonify({"status": "blocked", "msg": "لازم تكون مسلّحة وبوضع STABILIZE"})
    return jsonify({"status": "ok", "active": active})


@app.route('/stick')
def stick():
    try:
        r = _clamp(float(request.args.get('r', 0)))
        p = _clamp(float(request.args.get('p', 0)))
        y = _clamp(float(request.args.get('y', 0)))
    except ValueError:
        return jsonify({"status": "error", "msg": "قيم غير صالحة"}), 400
    return _set_ctl(r, p, y)


@app.route('/stick/center')
def stick_center():
    with lock:
        ctl.update(r=0.0, p=0.0, y=0.0, last=0.0)
    return jsonify({"status": "ok"})


@app.route('/yaw/<d>')
def yaw_cmd(d):
    if d == 'center':
        return stick_center()
    if d not in ('left', 'right'):
        return jsonify({"status": "error", "msg": "اتجاه غير معروف"}), 400
    return _set_ctl(0.0, 0.0, 1.0 if d == 'right' else -1.0)


def wait_ack(cmd_id, since, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        with lock:
            r = last_acks.get(cmd_id)
        if r and r[1] >= since:
            return r[0]
        time.sleep(0.05)
    return None


@app.route("/camera_only")
def camera_only():
    return render_template("camera_only.html")

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/sdr')
def sdr_data():
    d = read_sdr()
    if not d:
        return jsonify({"error": "ما فيه بيانات SDR. هل خدمة sdr-scanner شغالة؟"})
    d['age_s'] = round(time.time() - d.get('time', 0), 1)
    return jsonify(d)


@app.route('/sdr/baseline', methods=['POST'])
def sdr_baseline():
    try:
        open(SDR_REQ, 'w').close()
        return jsonify({"status": "ok", "msg": "بدأت المعايرة"})
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)}), 500


@app.route('/telemetry')
def get_telemetry():
    now = time.time()
    with lock:
        out = dict(telemetry)
        out['link_age_s'] = round(now - last_hb_time, 1) if last_hb_time else None
        out['link_ok'] = bool(last_hb_time and now - last_hb_time < 3)
        out['messages'] = list(status_texts)
        out['msg_types'] = sorted(k for k, v in seen_types.items() if now - v < 5)
        out['ctl_active'] = ctl['active']
        out['channels'] = channel_states(now)
        out['events'] = list(events)
    out['channels']['rf'] = sdr_state(now)
    return jsonify(out)

@app.route('/camera_feed')
def camera_feed():
    def generate():
        while True:
            try:
                r = requests.get('http://localhost:8080/?action=stream', stream=True, timeout=5)
                for chunk in r.iter_content(chunk_size=2048):
                    if chunk:
                        yield chunk
            except Exception as e:
                print(f"[Camera Error] {e}")
                time.sleep(1)
                continue
    return Response(generate(), mimetype='multipart/x-mixed-replace; boundary=boundarydonotcross')


# [تعديل] نفس الأوامر ونفس القيم، لكن ننتظر رد الـPixhawk ونرجعه للموقع
COMMANDS = {
    'arm':     (400, [1, 0, 0, 0, 0, 0, 0]),
    'disarm':  (400, [0, 0, 0, 0, 0, 0, 0]),
    'takeoff': (22,  [0, 0, 0, 0, 0, 0, 10]),
    'land':    (21,  [0, 0, 0, 0, 0, 0, 0]),
}

@app.route('/command/<cmd>')
def send_command(cmd):
    if cmd not in COMMANDS:
        return jsonify({"status": "error", "msg": f"أمر غير معروف: {cmd}"}), 400
    with lock:
        armed = telemetry.get('armed')
    # [تعديل 4] بدل FAILED المحيّر لما تكون الحالة مطلوبة أصلاً
    if cmd == 'arm' and armed is True:
        return jsonify({"status": "ok", "result": "مسلّحة أصلاً"})
    if cmd == 'disarm' and armed is False:
        return jsonify({"status": "ok", "result": "مفصولة أصلاً"})
    try:
        cmd_id, p = COMMANDS[cmd]
        sent = time.time()
        companion.mav.command_long_send(1, 0, cmd_id, 0, *p)
        result = wait_ack(cmd_id, sent)
        print(f"[CMD] {cmd} -> {result}")
        if result is None:
            return jsonify({"status": "no_ack", "msg": "ما وصل رد من الـPixhawk"})
        name = mavutil.mavlink.enums['MAV_RESULT'][result].name
        with lock:
            texts = list(status_texts)
        status = "ok" if result == mavutil.mavlink.MAV_RESULT_ACCEPTED else "rejected"
        return jsonify({"status": status, "result": name, "messages": texts})
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)})


# ما يستخدمه الموقع الحين. معروف إن type_mask=1023 يلغي الأمر، ويحتاج GUIDED.
@app.route('/move/<direction>/<speed>')
def move_drone(direction, speed):
    try:
        speed = float(speed)
        vx, vy, vz = 0, 0, 0
        if direction == 'forward':
            vx = speed
        elif direction == 'back':
            vx = -speed
        elif direction == 'right':
            vy = speed
        elif direction == 'left':
            vy = -speed
        elif direction == 'up':
            vz = -speed
        elif direction == 'down':
            vz = speed
        type_mask = 1 | 2 | 4 | 8 | 16 | 32 | 64 | 128 | 256 | 512
        companion.mav.set_position_target_local_ned_send(0, 1, 0, 1, type_mask, 0, 0, 0, vx, vy, vz, 0, 0, 0, 0, 0)
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"status": "error", "msg": str(e)})

if __name__ == '__main__':
    threading.Thread(target=read_telemetry, daemon=True).start()
    threading.Thread(target=send_heartbeat, daemon=True).start()
    threading.Thread(target=request_streams, daemon=True).start()
    threading.Thread(target=control_loop, daemon=True).start()
    threading.Thread(target=event_watcher, daemon=True).start()
    print("[*] سيرفر Flask شغال على http://0.0.0.0:5000")
    app.run(host='0.0.0.0', port=5000, debug=False)
