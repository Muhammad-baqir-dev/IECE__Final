# HydroPulse Pico telemetry integration template.
# Configure WIFI_SSID, WIFI_PASSWORD, API_URL and INGEST_KEY before use.
# This version reports readings to the website; it does not add remote controls.

from machine import ADC, Pin, time_pulse_us
import time
import network
import ujson
import urequests

WIFI_SSID = "HU-AltStdev"
WIFI_PASSWORD = "0r!!A!!487St"
API_URL = "https://hydrolab-production.up.railway.app/api/ingest"
# Set INGEST_KEY to match the INGEST_KEY variable in your Railway service settings.
# Get this value from: Railway dashboard → energetic-creativity → hydrolab → Variables → INGEST_KEY
INGEST_KEY = "YOUR_INGEST_KEY_FROM_RAILWAY"
REPORT_INTERVAL_MS = 2500

water_sensor = ADC(Pin(27))
buzzer = Pin(15, Pin.OUT)
enb = Pin(2, Pin.OUT)
in4 = Pin(3, Pin.OUT)
in3 = Pin(4, Pin.OUT)
trig = Pin(28, Pin.OUT)
echo = Pin(22, Pin.IN)

WATER_THRESHOLD = 37000
TANK_EMPTY_CM = 11.7
SR04_PRIORITY_CM = 5.0
WARNING_MAX_CM = 6.0
FULL_STOP_CM = 4.5

# Existing local hardware logic is retained; website telemetry is added separately.
def motor_on():
    global motor_is_on
    if not motor_is_on:
        in3.value(1)
        in4.value(0)
        enb.value(1)
        motor_is_on = True

def motor_off():
    global motor_is_on
    if motor_is_on:
        enb.value(0)
        in3.value(0)
        in4.value(0)
        motor_is_on = False

def get_water_level():
    total = 0
    for _ in range(5):
        total += water_sensor.read_u16()
        time.sleep(0.005)
    return total // 5

def single_ping_cm():
    trig.value(0)
    time.sleep_us(2)
    trig.value(1)
    time.sleep_us(10)
    trig.value(0)
    duration = time_pulse_us(echo, 1, 30000)
    if duration < 0:
        return TANK_EMPTY_CM
    dist = (duration * 0.0343) / 2
    return TANK_EMPTY_CM if dist > (TANK_EMPTY_CM + 1.5) else dist

def get_distance_cm():
    readings = [single_ping_cm(), single_ping_cm(), single_ping_cm()]
    readings.sort()
    return readings[1]

wifi = network.WLAN(network.STA_IF)
wifi.active(True)
try:
    wifi.connect(WIFI_SSID, WIFI_PASSWORD)
    start = time.ticks_ms()
    while not wifi.isconnected() and time.ticks_diff(time.ticks_ms(), start) < 20000:
        time.sleep(1)
    print("Wi-Fi:", "connected" if wifi.isconnected() else "not connected")
except Exception as e:
    print("Wi-Fi setup error:", e)

motor_is_on = False
motor_on()
buzzer.value(0)
print("Startup -> local control loop running")
time.sleep(3)
last_beep_time = time.ticks_ms()
last_report_time = time.ticks_ms()

while True:
    sensor_value = get_water_level()
    distance = get_distance_cm()
    water_depth = max(0.0, TANK_EMPTY_CM - distance)
    print("HW-038:", sensor_value, "| Dist:", distance, "cm | Depth:", water_depth, "cm")

    # Existing local decision logic
    if distance < FULL_STOP_CM or sensor_value < WATER_THRESHOLD:
        motor_off()
    else:
        motor_on()

    if distance <= SR04_PRIORITY_CM:
        if distance < FULL_STOP_CM:
            buzzer.value(1)
        else:
            now = time.ticks_ms()
            if time.ticks_diff(now, last_beep_time) >= 250:
                buzzer.toggle()
                last_beep_time = now
    else:
        if distance <= WARNING_MAX_CM or sensor_value < WATER_THRESHOLD:
            now = time.ticks_ms()
            if time.ticks_diff(now, last_beep_time) >= 250:
                buzzer.toggle()
                last_beep_time = now
        else:
            buzzer.value(0)

    # Report measured/derived telemetry periodically. motor_on is the output command,
    # not proof that the physical motor is running (no current sensor is present).
    now = time.ticks_ms()
    if time.ticks_diff(now, last_report_time) >= REPORT_INTERVAL_MS:
        last_report_time = now
        if wifi.isconnected():
            level_pct = min(100.0, max(0.0, (water_depth / TANK_EMPTY_CM) * 100.0))
            payload = {
                "level_pct": level_pct,
                "distance_mm": distance * 10,
                "water_depth_cm": water_depth,
                "motor_amps": None,
                "pipe_raw": sensor_value,
                "alarm_mode": 1 if buzzer.value() else 0,
                "uptime_s": time.ticks_ms() // 1000,
                "dry_timer_s": 0,
                "warn_pct": None,
                "stop_pct": None,
                "restart_pct": None,
                "sensor_ok": True,
                "motor_on": motor_is_on,
                "motor_running": motor_is_on,
                "water_in_pipe": sensor_value >= WATER_THRESHOLD,
                "fault": False,
                "fault_latched": False,
                "dry_alarm": False,
                "warn_alarm": distance <= WARNING_MAX_CM,
                "full_alarm": distance < FULL_STOP_CM,
                "tank_hold": distance < FULL_STOP_CM,
                "fault_code": "NONE",
                "motor_state": "RUNNING" if motor_is_on else "STOPPED",
                "fault_detail": "",
            }
            try:
                headers = {"Content-Type": "application/json", "X-API-Key": INGEST_KEY}
                response = urequests.post(API_URL, data=ujson.dumps(payload), headers=headers)
                print("API:", response.status_code)
                response.close()
            except Exception as e:
                print("API send failed:", e)
    time.sleep(0.05)
