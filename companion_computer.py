"""
Companion Computer - يربط Pixhawk بالموقع
"""
import time
import threading
from pymavlink import mavutil

FC_CONNECTION = "/dev/serial0"
FC_BAUD = 57600
EXTERNAL_PORT = "udpin:0.0.0.0:14570"

running = True

def relay_fc_to_external(fc, external):
    msg_count = 0
    while running:
        msg = fc.recv_match(blocking=True, timeout=1)
        if msg is None or msg.get_type() == 'BAD_DATA':
            continue
        # [تعديل] نمرر البايتات الأصلية بدون شرط target_system.
        # الشرط القديم كان يمنع التمرير لأن Flask ما كان يرسل heartbeat.
        # لو عنوان Flask ما انعرف لسا، الإرسال يُتجاهل بهدوء.
        try:
            external.write(msg.get_msgbuf())
        except Exception as e:
            print(f"[FC→EXT Error] {e}")
        msg_count += 1
        if msg_count % 200 == 0:
            print(f"[FC→EXT] تم تمرير {msg_count} رسالة")

def relay_external_to_fc(external, fc):
    print("[*] بانتظار اتصال Flask...")
    while running:
        msg = external.recv_match(blocking=True, timeout=1)
        if msg is None:
            continue
        msg_type = msg.get_type()
        # [تعديل] heartbeat حق Flask يبقى بين Flask والجسر، ما يوصل للـPixhawk
        # (عشان ما يتفعل GCS failsafe على انقطاع 4G بدون ما نقرر هذا)
        if msg_type in ("HEARTBEAT", "BAD_DATA"):
            continue
        print(f"[EXT→FC] أمر: {msg_type}")
        fc.write(msg.get_msgbuf())

def main():
    print("=== Companion Computer ===\n")
    print(f"[*] الاتصال بـ Pixhawk عبر {FC_CONNECTION} @ {FC_BAUD}...")
    fc = mavutil.mavlink_connection(FC_CONNECTION, baud=FC_BAUD)
    fc.wait_heartbeat()
    print(f"[+] متصل بـ Pixhawk! system={fc.target_system}\n")

    external = mavutil.mavlink_connection(EXTERNAL_PORT)

    t1 = threading.Thread(target=relay_fc_to_external, args=(fc, external), daemon=True)
    t2 = threading.Thread(target=relay_external_to_fc, args=(external, fc), daemon=True)
    t1.start()
    t2.start()

    print("=== الجسر شغال ===\n")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[*] إيقاف.")

if __name__ == "__main__":
    main()
