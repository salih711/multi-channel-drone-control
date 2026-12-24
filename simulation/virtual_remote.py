"""
Virtual Remote Control for ArduPilot SITL (GUIDED mode)
----------------------------------------------------------------
يتصل بالطائرة الافتراضية (SITL) عبر MAVLink، ويرسل أوامر سرعة
مستمرة بناءً على ضغطات الكيبورد - يحاكي عصا التحكم بالريموت.

يشتغل بوضع GUIDED فقط (لأن هذا الوضع يقبل أوامر MAVLink مباشرة،
بعكس RC Override اللي ما يشتغل بـ GUIDED كما أثبتنا بالتجربة).

المفاتيح:
  W / S      -> حركة أمام / خلف
  A / D      -> حركة يسار / يمين
  Up / Down  -> صعود / نزول (ارتفاع)
  Q          -> خروج

يرسل أمر جديد كل 200 مللي ثانية طول ما المفتاح مضغوط (Held).
"""

import time
import threading
from pymavlink import mavutil
from pynput import keyboard

# ------------------ الإعدادات ------------------
CONNECTION_STRING = "udpin:0.0.0.0:14560"  # نستقبل من MAVProxy عبر output add
SPEED = 2.0          # م/ث للحركة الأفقية
CLIMB_SPEED = 1.0     # م/ث للصعود/النزول
SEND_RATE_HZ = 5       # عدد الأوامر بالثانية (5 = كل 200ms)

# حالة المفاتيح المضغوطة حالياً
pressed_keys = set()
running = True


def on_press(key):
    try:
        pressed_keys.add(key.char.lower())
    except AttributeError:
        if key == keyboard.Key.up:
            pressed_keys.add("up")
        elif key == keyboard.Key.down:
            pressed_keys.add("down")


def on_release(key):
    global running
    try:
        pressed_keys.discard(key.char.lower())
        if key.char.lower() == "q":
            running = False
            return False
    except AttributeError:
        if key == keyboard.Key.up:
            pressed_keys.discard("up")
        elif key == keyboard.Key.down:
            pressed_keys.discard("down")


def compute_velocity():
    """يحسب سرعة الحركة (vx, vy, vz) بناءً على المفاتيح المضغوطة حالياً."""
    vx = vy = vz = 0.0

    if "w" in pressed_keys:
        vx += SPEED   # أمام
    if "s" in pressed_keys:
        vx -= SPEED   # خلف
    if "d" in pressed_keys:
        vy += SPEED   # يمين
    if "a" in pressed_keys:
        vy -= SPEED   # يسار
    if "up" in pressed_keys:
        vz -= CLIMB_SPEED  # صعود (Z سالب = فوق بمرجع NED)
    if "down" in pressed_keys:
        vz += CLIMB_SPEED  # نزول

    return vx, vy, vz


def send_velocity(master, vx, vy, vz):
    """يرسل أمر سرعة عبر SET_POSITION_TARGET_LOCAL_NED (type_mask يفعّل السرعة بس)."""
    # type_mask: نفعّل بس حقول velocity (نتجاهل position/accel/yaw)
    type_mask = (
        mavutil.mavlink.POSITION_TARGET_TYPEMASK_X_IGNORE
        | mavutil.mavlink.POSITION_TARGET_TYPEMASK_Y_IGNORE
        | mavutil.mavlink.POSITION_TARGET_TYPEMASK_Z_IGNORE
        | mavutil.mavlink.POSITION_TARGET_TYPEMASK_AX_IGNORE
        | mavutil.mavlink.POSITION_TARGET_TYPEMASK_AY_IGNORE
        | mavutil.mavlink.POSITION_TARGET_TYPEMASK_AZ_IGNORE
        | mavutil.mavlink.POSITION_TARGET_TYPEMASK_YAW_IGNORE
        | mavutil.mavlink.POSITION_TARGET_TYPEMASK_YAW_RATE_IGNORE
    )

    master.mav.set_position_target_local_ned_send(
        0,  # time_boot_ms (0 = الآن)
        master.target_system,
        master.target_component,
        mavutil.mavlink.MAV_FRAME_LOCAL_NED,
        type_mask,
        0, 0, 0,       # position (متجاهلة)
        vx, vy, vz,    # velocity م/ث
        0, 0, 0,       # acceleration (متجاهلة)
        0, 0           # yaw, yaw_rate (متجاهلة)
    )


def main():
    print(f"[*] الاتصال بـ {CONNECTION_STRING} ...")
    master = mavutil.mavlink_connection(CONNECTION_STRING)

    print("[*] بانتظار Heartbeat من الطائرة ...")
    master.wait_heartbeat()
    print(f"[+] تم الاتصال! target_system={master.target_system}, "
          f"target_component={master.target_component}")

    print("\n=== الريموت الافتراضي جاهز ===")
    print("W/A/S/D: حركة أفقية | Up/Down: ارتفاع | Q: خروج\n")

    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.start()

    period = 1.0 / SEND_RATE_HZ
    try:
        while running:
            vx, vy, vz = compute_velocity()
            send_velocity(master, vx, vy, vz)
            if vx or vy or vz:
                print(f"\r[TX] vx={vx:+.1f} vy={vy:+.1f} vz={vz:+.1f}   ", end="")
            time.sleep(period)
    except KeyboardInterrupt:
        pass
    finally:
        # نوقف الحركة قبل الخروج (أمان)
        send_velocity(master, 0, 0, 0)
        print("\n[*] تم إيقاف الحركة والخروج.")


if __name__ == "__main__":
    main()
