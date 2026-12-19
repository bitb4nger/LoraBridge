# LoRaBridge gateway firmware for the Raspberry Pi Pico (RP2040) + SX1276.
#
# Receives LoRa packets and prints each one to USB serial as a JSON line.
# Accepts commands on USB serial (one per line):
#   TX <hex>            transmit bytes, e.g.  TX 48656c6c6f
#   SET <key> <value>   change radio setting: freq sf bw cr power sync
#   STATUS              print config and counters
#   PING                prints {"type":"pong"}

import sys
import time
import json
import select
import ubinascii
from machine import Pin, SPI
from sx1276 import SX1276

# ---- Wiring (SPI0, all on the Pico's GP18+ side; GP14-17 left free) ---------
#   SX1276   Pico pin   GPIO
#   VCC      36         3V3(OUT)   - never 5 V / VBUS
#   GND      28         GND
#   SCK      24         GP18
#   MOSI     25         GP19
#   MISO     26         GP20
#   NSS/CS   27         GP21
#   RST      29         GP22
#   DIO0     31         GP26
PIN_SCK, PIN_MOSI, PIN_MISO = 18, 19, 20
PIN_CS, PIN_RST, PIN_DIO0 = 21, 22, 26

# ---- Radio settings: every node must match these ----------------------------
RADIO = {
    "freq": 915.0,   # MHz
    "sf": 9,         # spreading factor 7-12 (higher = longer range, slower)
    "bw": 125,       # kHz
    "cr": 5,         # coding rate 4/5
    "power": 14,     # dBm (2-20)
    "sync": 0x12,    # private network sync word
}

HEALTH_CHECK_S = 30
STATUS_EVERY_S = 300

led = Pin(25, Pin.OUT)  # onboard LED on the original Pico


def emit(obj, extra=None):
    if extra:
        obj = dict(obj)
        obj.update(extra)
    print(json.dumps(obj))


def make_radio():
    spi = SPI(0, baudrate=5000000, polarity=0, phase=0,
              sck=Pin(PIN_SCK), mosi=Pin(PIN_MOSI), miso=Pin(PIN_MISO))
    return SX1276(spi, Pin(PIN_CS), Pin(PIN_RST), Pin(PIN_DIO0, Pin.IN), **RADIO)


def start_radio():
    """Keep trying until the radio answers, so a loose wire shows up as
    error lines on the serial port instead of a silent board."""
    while True:
        try:
            r = make_radio()
            r.receive()
            emit({"type": "boot", "chip": "sx1276", "version": r.version}, r.cfg)
            return r
        except Exception as e:
            emit({"type": "error", "msg": "radio init failed: %s" % e})
            for _ in range(10):
                led.toggle()
                time.sleep_ms(250)


radio = start_radio()
stats = {"rx": 0, "crc_err": 0, "tx": 0, "tx_fail": 0, "reinit": 0}
boot_ms = time.ticks_ms()


def status():
    extra = dict(stats)
    extra.update(radio.cfg)
    emit({"type": "status", "uptime_s": time.ticks_diff(time.ticks_ms(), boot_ms) // 1000}, extra)


def handle(line):
    global radio
    parts = line.strip().split()
    if not parts:
        return
    cmd = parts[0].upper()
    try:
        if cmd == "TX" and len(parts) == 2:
            data = ubinascii.unhexlify(parts[1])
            ok = radio.send(data)
            stats["tx" if ok else "tx_fail"] += 1
            radio.receive()
            emit({"type": "tx", "ok": ok, "len": len(data)})
        elif cmd == "SET" and len(parts) == 3:
            key, val = parts[1].lower(), parts[2]
            val = int(val, 0) if key in ("sf", "cr", "power", "sync") else float(val)
            cfg = radio.configure(**{key: val})
            RADIO[key] = cfg[key]  # only keep settings the radio accepted
            radio.receive()
            emit({"type": "config"}, cfg)
        elif cmd == "STATUS":
            status()
        elif cmd == "PING":
            emit({"type": "pong"})
        else:
            emit({"type": "error", "msg": "unknown command: " + line.strip()[:40]})
    except Exception as e:
        radio.receive()
        emit({"type": "error", "msg": "%s: %s" % (cmd, e)})


poller = select.poll()
poller.register(sys.stdin, select.POLLIN)
buf = ""
last_health = last_status = time.ticks_ms()

while True:
    # Incoming LoRa packets
    try:
        pkt = radio.poll()
    except Exception as e:
        pkt = None
        emit({"type": "error", "msg": "rx: %s" % e})
    if pkt:
        led.on()
        if pkt["crc_ok"]:
            stats["rx"] += 1
        else:
            stats["crc_err"] += 1
        emit({"type": "rx", "data": ubinascii.hexlify(pkt["data"]).decode(),
              "len": len(pkt["data"]), "rssi": pkt["rssi"], "snr": pkt["snr"],
              "crc_ok": pkt["crc_ok"]})
        led.off()

    # Commands from the laptop
    while poller.poll(0):
        ch = sys.stdin.read(1)
        if ch in ("\n", "\r"):
            if buf:
                handle(buf)
            buf = ""
        elif len(buf) < 600:
            buf += ch

    now = time.ticks_ms()
    # Health check: if the radio browned out or dropped out of receive,
    # put it back (or rebuild it) without needing a reboot.
    if time.ticks_diff(now, last_health) > HEALTH_CHECK_S * 1000:
        last_health = now
        try:
            if radio.read(0x42) != 0x12:
                raise OSError("radio not responding")
            if not radio.in_rx():
                radio.receive()
        except Exception as e:
            emit({"type": "error", "msg": "health: %s, reinitializing" % e})
            stats["reinit"] += 1
            radio = start_radio()

    if time.ticks_diff(now, last_status) > STATUS_EVERY_S * 1000:
        last_status = now
        status()

    time.sleep_ms(5)
