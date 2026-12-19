#!/usr/bin/env python3
"""LoRaBridge: reads JSON lines from the Pico gateway over USB serial and
publishes them to MQTT, with Home Assistant discovery.

Topics (base_topic defaults to "lora"):
  lora/bridge/status      online / offline (retained; offline = last will)
  lora/bridge/state       JSON: last RSSI/SNR, packet counters, radio config
  lora/rx                 JSON for every packet received
  lora/node/<id>/state    JSON readings from nodes that send an "id"
  lora/tx                 publish hex here to transmit it   (e.g. 48656c6c6f)
  lora/cmd                publish a raw gateway command      (e.g. SET sf 10)
"""
import argparse
import datetime as dt
import glob
import json
import logging
import os
import re
import threading
import time
import tomllib
from pathlib import Path

import serial
import paho.mqtt.client as mqtt

log = logging.getLogger("lora_bridge")

# Known field names -> Home Assistant sensor metadata. Anything else still
# becomes a plain sensor.
FIELD_META = {
    "temperature": {"unit_of_measurement": "°C", "device_class": "temperature"},
    "temp": {"unit_of_measurement": "°C", "device_class": "temperature"},
    "humidity": {"unit_of_measurement": "%", "device_class": "humidity"},
    "battery": {"unit_of_measurement": "%", "device_class": "battery"},
    "voltage": {"unit_of_measurement": "V", "device_class": "voltage"},
    "battery_v": {"unit_of_measurement": "V", "device_class": "voltage"},
    "pressure": {"unit_of_measurement": "hPa", "device_class": "pressure"},
    "rssi": {"unit_of_measurement": "dBm", "device_class": "signal_strength",
             "entity_category": "diagnostic"},
    "snr": {"unit_of_measurement": "dB", "entity_category": "diagnostic"},
}


def decode_packet(data: bytes):
    """Hook for binary node formats (e.g. the DOOR/ENVM/MOTN/POWR protocol).
    Return a dict with an "id" key and reading fields, or None if the packet
    isn't recognized. JSON-text packets are handled before this is called."""
    return None


def find_port(setting):
    if setting and setting != "auto":
        return setting
    for pattern in ("/dev/serial/by-id/*MicroPython*", "/dev/serial/by-id/*Pico*",
                    "/dev/ttyACM*"):
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[0]
    return None


def clean_id(s):
    return re.sub(r"[^a-z0-9_]+", "_", str(s).lower()).strip("_")[:32] or "node"


class Bridge:
    def __init__(self, cfg):
        self.scfg = cfg.get("serial", {})
        m = cfg.get("mqtt", {})
        self.base = m.get("base_topic", "lora").strip("/")
        self.prefix = m.get("discovery_prefix", "homeassistant").strip("/")
        self.discovery = bool(m.get("discovery", True))
        self.node_expire = int(m.get("node_expire_s", 0))
        self.ser = None
        self.ser_lock = threading.Lock()
        self.state = {"packets": 0, "crc_errors": 0, "last_rssi": None,
                      "last_snr": None, "last_seen": None}
        self.known = {}  # node id -> set of discovered fields

        client_id = f"lora-bridge-{os.getpid()}"
        try:
            self.mq = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        except AttributeError:  # paho-mqtt 1.x
            self.mq = mqtt.Client(client_id=client_id)
        if m.get("username"):
            self.mq.username_pw_set(m["username"], m.get("password"))
        self.mq.will_set(f"{self.base}/bridge/status", "offline", qos=1, retain=True)
        self.mq.on_connect = self._on_connect
        self.mq.on_message = self._on_message
        self.mq.reconnect_delay_set(1, 60)
        host, port = m.get("host", "127.0.0.1"), int(m.get("port", 1883))
        log.info("MQTT: connecting to %s:%d", host, port)
        self.mq.connect_async(host, port, keepalive=60)
        self.mq.loop_start()

    # ---- MQTT ------------------------------------------------------------
    def _on_connect(self, client, userdata, flags, rc, *extra):
        failed = rc.is_failure if hasattr(rc, "is_failure") else rc != 0
        if failed:
            log.warning("MQTT: connect refused (%s) - check username/password", rc)
            return
        log.info("MQTT: connected")
        client.subscribe([(f"{self.base}/tx", 1), (f"{self.base}/cmd", 1),
                          (f"{self.prefix}/status", 0)])
        self._publish_status()
        if self.discovery:
            self._bridge_discovery()
            for node, fields in self.known.items():
                for f in fields:
                    self._field_discovery(node, f)

    def _on_message(self, client, userdata, msg):
        payload = msg.payload.decode(errors="replace").strip()
        if msg.topic == f"{self.base}/tx":
            hexdata = payload.replace(" ", "")
            if re.fullmatch(r"(?:[0-9a-fA-F]{2}){1,255}", hexdata):
                self.send_line(f"TX {hexdata}")
            else:
                log.warning("lora/tx: expected 1-255 bytes of hex, got %r", payload[:60])
        elif msg.topic == f"{self.base}/cmd":
            self.send_line(payload)
        elif msg.topic == f"{self.prefix}/status" and payload == "online" and self.discovery:
            self._bridge_discovery()
            for node, fields in self.known.items():
                for f in fields:
                    self._field_discovery(node, f)

    def _publish_status(self):
        online = "online" if self.ser else "offline"
        self.mq.publish(f"{self.base}/bridge/status", online, qos=1, retain=True)

    def _device(self):
        return {"identifiers": ["lora_bridge"], "name": "LoRa Bridge",
                "model": "Pico + SX1276 gateway", "manufacturer": "LoRaBridge"}

    def _bridge_discovery(self):
        sensors = {
            "last_rssi": ("Last RSSI", FIELD_META["rssi"]),
            "last_snr": ("Last SNR", FIELD_META["snr"]),
            "packets": ("Packets received", {"state_class": "total_increasing"}),
            "crc_errors": ("CRC errors", {"state_class": "total_increasing",
                                          "entity_category": "diagnostic"}),
            "last_seen": ("Last packet", {"device_class": "timestamp"}),
        }
        for key, (name, meta) in sensors.items():
            cfg = {"name": name, "unique_id": f"lora_bridge_{key}",
                   "state_topic": f"{self.base}/bridge/state",
                   "value_template": "{{ value_json.%s }}" % key,
                   "availability_topic": f"{self.base}/bridge/status",
                   "device": self._device(), **meta}
            self.mq.publish(f"{self.prefix}/sensor/lora_bridge/{key}/config",
                            json.dumps(cfg), qos=1, retain=True)

    def _field_discovery(self, node, field):
        cfg = {"name": field.replace("_", " ").capitalize(),
               "unique_id": f"lora_{node}_{field}",
               "state_topic": f"{self.base}/node/{node}/state",
               "value_template": "{{ value_json['%s'] }}" % field,
               "device": {"identifiers": [f"lora_{node}"], "name": f"LoRa {node}",
                          "via_device": "lora_bridge"},
               **FIELD_META.get(field, {})}
        if self.node_expire:
            cfg["expire_after"] = self.node_expire
        self.mq.publish(f"{self.prefix}/sensor/lora_{node}/{field}/config",
                        json.dumps(cfg), qos=1, retain=True)

    # ---- packets ---------------------------------------------------------
    def handle_line(self, line):
        try:
            msg = json.loads(line)
        except ValueError:
            log.debug("serial (not JSON): %s", line[:120])
            return
        t = msg.get("type")
        if t == "rx":
            self.handle_rx(msg)
        elif t in ("boot", "status", "config"):
            log.info("gateway %s: %s", t, {k: v for k, v in msg.items() if k != "type"})
            self.state["radio"] = {k: msg[k] for k in ("freq", "sf", "bw", "cr", "power", "sync")
                                   if k in msg}
            self._publish_state()
        elif t == "error":
            log.warning("gateway error: %s", msg.get("msg"))
        elif t == "tx":
            log.info("gateway tx: ok=%s len=%s", msg.get("ok"), msg.get("len"))

    def handle_rx(self, msg):
        now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        if not msg.get("crc_ok", True):
            self.state["crc_errors"] += 1
            self._publish_state()
            log.info("rx: CRC error (rssi %s)", msg.get("rssi"))
            return
        try:
            data = bytes.fromhex(msg.get("data", ""))
        except ValueError:
            return
        self.state.update(packets=self.state["packets"] + 1, last_rssi=msg.get("rssi"),
                          last_snr=msg.get("snr"), last_seen=now)
        self._publish_state()
        event = {"time": now, "data": data.hex(), "len": len(data),
                 "rssi": msg.get("rssi"), "snr": msg.get("snr")}
        try:
            event["text"] = data.decode()
        except UnicodeDecodeError:
            pass
        self.mq.publish(f"{self.base}/rx", json.dumps(event), qos=1)

        reading = None
        if "text" in event:
            try:
                obj = json.loads(event["text"])
                if isinstance(obj, dict) and "id" in obj:
                    reading = obj
            except ValueError:
                pass
        if reading is None:
            try:
                reading = decode_packet(data)
            except Exception as e:
                log.warning("decode_packet failed: %s", e)
        if reading:
            self.handle_reading(reading, msg)
        log.info("rx %dB rssi=%s snr=%s %s", len(data), msg.get("rssi"), msg.get("snr"),
                 event.get("text", data.hex())[:80])

    def handle_reading(self, reading, msg):
        node = clean_id(reading.pop("id"))
        reading = {clean_id(k): v for k, v in reading.items()
                   if isinstance(v, (int, float, str, bool))}
        reading["rssi"], reading["snr"] = msg.get("rssi"), msg.get("snr")
        fields = self.known.setdefault(node, set())
        if self.discovery:
            for f in reading:
                if f not in fields:
                    self._field_discovery(node, f)
        fields.update(reading)
        self.mq.publish(f"{self.base}/node/{node}/state", json.dumps(reading), qos=1,
                        retain=True)

    def _publish_state(self):
        self.mq.publish(f"{self.base}/bridge/state", json.dumps(self.state), qos=1,
                        retain=True)

    # ---- serial ----------------------------------------------------------
    def send_line(self, line):
        with self.ser_lock:
            if not self.ser:
                log.warning("not sent, gateway not connected: %s", line[:60])
                return
            try:
                self.ser.write((line.strip() + "\n").encode())
            except serial.SerialException as e:
                log.warning("serial write failed: %s", e)

    def run(self):
        backoff = 1
        while True:
            port = find_port(self.scfg.get("port", "auto"))
            if not port:
                log.warning("no Pico found on USB, retrying in %ds", backoff)
            else:
                try:
                    with self.ser_lock:
                        self.ser = serial.Serial(port, int(self.scfg.get("baud", 115200)),
                                                 timeout=1)
                    log.info("serial: opened %s", port)
                    self._publish_status()
                    self.send_line("STATUS")
                    backoff = 1
                    while True:
                        raw = self.ser.readline()
                        if raw:
                            self.handle_line(raw.decode(errors="replace").strip())
                except (serial.SerialException, OSError) as e:
                    log.warning("serial: %s", e)
                finally:
                    with self.ser_lock:
                        if self.ser:
                            try:
                                self.ser.close()
                            except Exception:
                                pass
                        self.ser = None
                    self._publish_status()
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)


def main():
    ap = argparse.ArgumentParser(description="Pico LoRa gateway -> MQTT bridge")
    ap.add_argument("-c", "--config", default=str(Path(__file__).with_name("config.toml")))
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = tomllib.loads(Path(args.config).read_text())
    Bridge(cfg).run()


if __name__ == "__main__":
    main()
