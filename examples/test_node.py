# LoRaBridge test node: a second Pico + SX1276 that sends a reading every
# 30 seconds. Copy sx1276.py and this file (saved as main.py) to the Pico.
#
# Packets are JSON text with an "id" field. The laptop bridge turns every
# other field into a Home Assistant sensor automatically.

import time
import json
from machine import Pin, SPI, ADC
from sx1276 import SX1276

NODE_ID = "test1"
INTERVAL_S = 30

# Must match the gateway exactly
RADIO = {"freq": 915.0, "sf": 9, "bw": 125, "cr": 5, "power": 14, "sync": 0x12}

# Same wiring as the gateway (see pico/main.py)
spi = SPI(0, baudrate=5000000, polarity=0, phase=0,
          sck=Pin(18), mosi=Pin(19), miso=Pin(20))
radio = SX1276(spi, Pin(21), Pin(22), Pin(26, Pin.IN), **RADIO)
led = Pin(25, Pin.OUT)
temp_adc = ADC(4)  # RP2040 internal temperature sensor


def chip_temp_c():
    v = temp_adc.read_u16() * 3.3 / 65535
    return round(27 - (v - 0.706) / 0.001721, 1)


count = 0
while True:
    count += 1
    msg = json.dumps({"id": NODE_ID, "count": count, "temperature": chip_temp_c()})
    led.on()
    ok = radio.send(msg.encode())
    led.off()
    print("sent" if ok else "TX FAILED", msg)
    radio.mode(0x00)  # sleep between sends
    time.sleep(INTERVAL_S)
