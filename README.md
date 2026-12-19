# LoRaBridge

A Raspberry Pi Pico + SX1276 (915 MHz) LoRa gateway that plugs into the homelab over USB. Remote sensor nodes send packets; the bridge publishes them to MQTT and Home Assistant picks them up automatically.

```
sensor node  ))) LoRa )))  Pico + SX1276  --USB-->  lora_bridge.py  -->  Mosquitto  -->  Home Assistant
```

## Wiring

Everything is on the Pico's GP18+ side, so GP14–GP17 stay free.

| SX1276 | Pico pin | GPIO |
|---|---|---|
| VCC | 36 | 3V3(OUT) — **never 5 V / VBUS** |
| GND | 28 | GND |
| SCK | 24 | GP18 |
| MOSI | 25 | GP19 |
| MISO | 26 | GP20 |
| NSS / CS | 27 | GP21 |
| RST | 29 | GP22 |
| DIO0 | 31 | GP26 |

**Connect the antenna before powering up.** Transmitting without one can damage the radio. A straight quarter-wave wire for 915 MHz is about 8.2 cm.

Pins are set at the top of `pico/main.py` if you need to move them.

## 1. Pico firmware

1. Hold **BOOTSEL**, plug the Pico into USB, and drag the MicroPython `.uf2` for the original Pico onto the `RPI-RP2` drive.
2. In Thonny (or `mpremote`), copy `pico/sx1276.py` and `pico/main.py` to the Pico.
3. Open the serial console. You should see:
   ```
   {"type": "boot", "chip": "sx1276", "version": 18, "freq": 915.0, "sf": 9, ...}
   ```
   If you see `radio init failed ... version 0x00` (or `0xff`), check the SPI wiring and 3V3.

Commands you can type in the console (one per line):

| Command | Does |
|---|---|
| `PING` | replies `{"type": "pong"}` |
| `STATUS` | config + counters |
| `TX 48656c6c6f` | transmits the hex bytes ("Hello") |
| `SET sf 10` | change `freq`, `sf`, `bw`, `cr`, `power`, `sync` until reboot |

Defaults (every node must match): 915.0 MHz, SF9, 125 kHz, CR 4/5, sync word 0x12, 14 dBm.

The firmware checks the radio every 30 s and puts it back into receive (or rebuilds it) if it stopped responding.

## 2. Bridge on the homelab

```
git clone https://github.com/bitb4nger/LoRaBridge.git
cd LoRaBridge/bridge
./install.sh
nano config.toml                 # MQTT username/password
```
Log out and back in once (for the `dialout` serial permission), then:
```
sudo systemctl start lora-bridge
journalctl -u lora-bridge -f
```
It finds the Pico on USB automatically and reconnects if it's unplugged.

## 3. Home Assistant

A **LoRa Bridge** device appears under Settings → Devices & Services → MQTT with Last RSSI, Last SNR, Packets received, CRC errors and Last packet.

Each node that sends JSON with an `id` gets its own device, with one sensor per field (plus RSSI/SNR). Known field names get units automatically: `temperature`, `humidity`, `battery`, `voltage`, `battery_v`, `pressure`.

## MQTT topics

| Topic | Payload |
|---|---|
| `lora/bridge/status` | `online` / `offline` (retained) |
| `lora/bridge/state` | counters, last RSSI/SNR, radio config (retained) |
| `lora/rx` | every packet: `data` (hex), `text` (if UTF-8), `rssi`, `snr`, `time` |
| `lora/node/<id>/state` | readings from that node (retained) |
| `lora/tx` | **publish** hex here to transmit it |
| `lora/cmd` | **publish** a gateway command, e.g. `SET sf 10` |

## Nodes

`examples/test_node.py` turns a second Pico + SX1276 into a test node: it sends `{"id": "test1", "count": N, "temperature": T}` every 30 s using the chip's internal temperature sensor. Copy `sx1276.py` and `test_node.py` (saved as `main.py`) to it.

The easiest node format is JSON text with an `id`. For compact binary packets (e.g. a DOOR/ENVM/MOTN/POWR protocol), fill in `decode_packet()` in `bridge/lora_bridge.py` to return a dict with an `id` and the readings.

## Testing without a second node

- `TX 48656c6c6f` in the Pico console should answer `{"type": "tx", "ok": true, "len": 5}`.
- From the homelab: `mosquitto_pub -h 127.0.0.1 -u jo -P '...' -t lora/tx -m 48656c6c6f`
- Watch everything: `mosquitto_sub -h 127.0.0.1 -u jo -P '...' -t 'lora/#' -v`
