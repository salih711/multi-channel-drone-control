# Multi-Channel Redundant Drone Control

نظام تحكم بدرون عبر أكثر من قناة اتصال، بحيث ما يعتمد على قناة واحدة.
A drone control system that uses several independent links instead of relying on one.

> [!WARNING]
> **صفحة التحكم ما فيها تسجيل دخول.** أي جهاز يوصل للمنفذ 5000 يقدر يسلّح المحركات.
> شغّلها داخل شبكة خاصة مثل Tailscale فقط، ولا تفتحها على الإنترنت العام. فك المراوح في أي اختبار أرضي.
>
> **The control page has no login.** Any device that can reach port 5000 can arm the motors.
> Run it only inside a private network such as Tailscale, and remove the propellers for bench tests.

## القنوات | Links

| القناة / Link | الاستخدام / Use |
|---|---|
| RC 2.4 GHz (FlySky) | الطيران اليدوي / Manual flight |
| 4G (SIM7600E) | صفحة الويب: أوامر وقياسات / Web page: commands and telemetry |
| SiK 915 MHz | قياسات عبر محطة أرضية مثل QGroundControl / Telemetry to a ground station |

## المعمارية | Architecture

```mermaid
flowchart LR
  B[Browser] -->|4G / Tailscale| F[flask_server.py :5000]
  F <-->|MAVLink UDP 14570| C[companion_computer.py]
  C <-->|/dev/serial0 57600| P[Pixhawk 6C]
  RC[RC 2.4 GHz] --> P
  G[Ground station] <-->|SiK 915 MHz| P
  S[RTL-SDR] --> X[sdr_scanner.py]
  X -->|sdr_latest.json| F
```

## القطع | Hardware

- Pixhawk 6C (ArduCopter)
- Raspberry Pi 4
- SIM7600E-L1C 4G modem
- SiK telemetry radio, 915 MHz
- FlySky FS-i6X + FS-iA6B
- RTL-SDR
- PM06 power module
- Mark4 8-inch frame, EMAX ECO II motors, SpeedyBee 60A 4-in-1 ESC
- USB camera (mjpg-streamer)

## الملفات | Files

| File | الوظيفة / Purpose |
|---|---|
| `flask_server.py` | سيرفر الويب: أوامر، قياسات، حالة القنوات / Web server |
| `templates/index.html` | واجهة التحكم / Control page |
| `companion_computer.py` | جسر MAVLink بين Flask وPixhawk / MAVLink bridge |
| `sdr_scanner.py` | مسح نطاقي GPS L1 و915 MHz / Spectrum scanner |
| `systemd/` | خدمات التشغيل / Service units |
| `simulation/` | تجارب SITL المبكرة بالكيبورد / Early SITL experiments |

## التشغيل | Running

على الراسبيري / On the Raspberry Pi:

```bash
sudo apt install rtl-sdr
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

python3 companion_computer.py   # terminal 1
python3 flask_server.py         # terminal 2
python3 sdr_scanner.py          # terminal 3, optional
```

بعدها افتح / Then open `http://<tailscale-ip>:5000`

بث الكاميرا يحتاج mjpg-streamer على المنفذ 8080.
The camera feed needs mjpg-streamer on port 8080.

## حالة الاختبارات | Test status

| البند / Item | الحالة / Status |
|---|---|
| التسليح عبر 4G والريموت مطفي وبدون GPS / Arming over 4G, RC off, no GPS | مُختبر على الأرض / Ground-tested |
| بث الكاميرا / Camera stream | يعمل بتأخير حوالي 5 ثوان / Works, about 5 s delay |
| زمن الشبكة عبر 4G / 4G ping | 85-134 ms |
| مقاومة التشويش / Resilience to jamming | **غير مُختبر / Not tested** |
| كشف التشويش بالـSDR / SDR jamming detection | **غير مُختبر / Not tested** |
| طيران مستقر / Stable flight | **غير موثّق / Not documented** |

## حدود معروفة | Known limitations

- لا يوجد تسجيل دخول. / No authentication.
- صفحة `/camera_only` ناقص ملفها `camera_only.html`. / `/camera_only` needs `camera_only.html`, which is not included yet.
- خدمات systemd للسيرفر والجسر والـ4G غير مضافة بعد. / systemd units for the server, bridge and 4G link are not included yet.
- أوامر التسليح تُرسل بطلب GET. / Arm commands use GET requests.
- `/move` لا يعمل: قيمة `type_mask` تلغي الأمر. / `/move` has no effect because of its `type_mask`.
- `/stick` للعرض الأرضي بمراوح مفكوكة فقط. / `/stick` is for ground demos with propellers removed only.
- قراءات الـSDR نسبية وليست dBm معايرة. / SDR readings are relative, not calibrated dBm.
