# SX1276 / RFM95-style LoRa driver for MicroPython (Raspberry Pi Pico).
# Register-level, no dependencies. Explicit header, CRC on, LoRa mode only.

from machine import Pin
import time

REG_FIFO = 0x00
REG_OP_MODE = 0x01
REG_FRF_MSB = 0x06
REG_FRF_MID = 0x07
REG_FRF_LSB = 0x08
REG_PA_CONFIG = 0x09
REG_OCP = 0x0B
REG_LNA = 0x0C
REG_FIFO_ADDR_PTR = 0x0D
REG_FIFO_TX_BASE = 0x0E
REG_FIFO_RX_BASE = 0x0F
REG_FIFO_RX_CURRENT = 0x10
REG_IRQ_FLAGS = 0x12
REG_RX_NB_BYTES = 0x13
REG_PKT_SNR = 0x19
REG_PKT_RSSI = 0x1A
REG_MODEM_CONFIG1 = 0x1D
REG_MODEM_CONFIG2 = 0x1E
REG_PREAMBLE_MSB = 0x20
REG_PREAMBLE_LSB = 0x21
REG_PAYLOAD_LENGTH = 0x22
REG_MODEM_CONFIG3 = 0x26
REG_DETECT_OPTIMIZE = 0x31
REG_DETECTION_THRESHOLD = 0x37
REG_SYNC_WORD = 0x39
REG_DIO_MAPPING1 = 0x40
REG_VERSION = 0x42
REG_PA_DAC = 0x4D

MODE_LORA = 0x80
MODE_SLEEP = 0x00
MODE_STDBY = 0x01
MODE_TX = 0x03
MODE_RX_CONT = 0x05

IRQ_TX_DONE = 0x08
IRQ_CRC_ERR = 0x20
IRQ_RX_DONE = 0x40

# Bandwidth in kHz -> register value
BANDWIDTHS = {7.8: 0, 10.4: 1, 15.6: 2, 20.8: 3, 31.25: 4,
              41.7: 5, 62.5: 6, 125: 7, 250: 8, 500: 9}


class SX1276:
    def __init__(self, spi, cs, rst, dio0=None, **cfg):
        self.spi = spi
        self.cs = cs
        self.rst = rst
        self.dio0 = dio0
        self.cs.init(Pin.OUT, value=1)
        self.rst.init(Pin.OUT, value=1)
        self.reset()
        self.version = self.read(REG_VERSION)
        if self.version != 0x12:
            raise OSError("SX1276 not found (version 0x%02x) - check wiring/3V3" % self.version)
        # LoRa mode can only be selected from sleep.
        self.write(REG_OP_MODE, MODE_SLEEP)
        self.write(REG_OP_MODE, MODE_LORA | MODE_SLEEP)
        time.sleep_ms(10)
        self.write(REG_FIFO_TX_BASE, 0x00)
        self.write(REG_FIFO_RX_BASE, 0x00)
        self.write(REG_LNA, 0x23)  # max LNA gain + HF boost
        self.cfg = {"freq": 915.0, "sf": 9, "bw": 125, "cr": 5,
                    "power": 14, "sync": 0x12, "preamble": 8}
        self.configure(**cfg)

    # ---- low level -------------------------------------------------------
    def reset(self):
        self.rst(0)
        time.sleep_ms(10)
        self.rst(1)
        time.sleep_ms(10)

    def read(self, reg):
        self.cs(0)
        self.spi.write(bytes([reg & 0x7F]))
        b = self.spi.read(1)
        self.cs(1)
        return b[0]

    def write(self, reg, val):
        self.cs(0)
        self.spi.write(bytes([reg | 0x80, val & 0xFF]))
        self.cs(1)

    def _read_fifo(self, n):
        self.cs(0)
        self.spi.write(bytes([REG_FIFO]))
        data = self.spi.read(n)
        self.cs(1)
        return data

    def _write_fifo(self, data):
        self.cs(0)
        self.spi.write(bytes([REG_FIFO | 0x80]))
        self.spi.write(data)
        self.cs(1)

    def mode(self, m):
        self.write(REG_OP_MODE, MODE_LORA | m)

    # ---- configuration ---------------------------------------------------
    def configure(self, **cfg):
        """Set any of: freq (MHz), sf (7-12), bw (kHz), cr (5-8 = 4/5..4/8),
        power (dBm, 2-20), sync (byte), preamble (symbols)."""
        for k in cfg:
            if k not in self.cfg:
                raise ValueError("unknown setting: " + k)
        c = self.cfg
        c.update(cfg)
        c["sf"] = max(7, min(12, int(c["sf"])))
        c["cr"] = max(5, min(8, int(c["cr"])))
        c["power"] = max(2, min(20, int(c["power"])))
        bw = min(BANDWIDTHS, key=lambda b: abs(b - float(c["bw"])))
        c["bw"] = bw

        self.mode(MODE_STDBY)

        # Frequency: Frf = f * 2^19 / 32 MHz. Integer math: the Pico's
        # floats are single precision and would land off-channel.
        khz = int(float(c["freq"]) * 1000 + 0.5)
        frf = (khz * 524288) // 32000
        self.write(REG_FRF_MSB, (frf >> 16) & 0xFF)
        self.write(REG_FRF_MID, (frf >> 8) & 0xFF)
        self.write(REG_FRF_LSB, frf & 0xFF)

        self.write(REG_MODEM_CONFIG1, (BANDWIDTHS[bw] << 4) | ((c["cr"] - 4) << 1))
        self.write(REG_MODEM_CONFIG2, (c["sf"] << 4) | 0x04)  # CRC on
        symbol_ms = (1 << c["sf"]) / bw
        ldro = 0x08 if symbol_ms > 16 else 0x00  # required for long symbols
        self.write(REG_MODEM_CONFIG3, 0x04 | ldro)  # AGC auto
        self.write(REG_DETECT_OPTIMIZE, 0xC3)
        self.write(REG_DETECTION_THRESHOLD, 0x0A)
        self.write(REG_PREAMBLE_MSB, (c["preamble"] >> 8) & 0xFF)
        self.write(REG_PREAMBLE_LSB, c["preamble"] & 0xFF)
        self.write(REG_SYNC_WORD, c["sync"] & 0xFF)

        # PA_BOOST output (RFM95-style modules).
        p = c["power"]
        if p > 17:
            self.write(REG_PA_DAC, 0x87)        # +20 dBm mode
            self.write(REG_PA_CONFIG, 0x80 | (p - 5))
            self.write(REG_OCP, 0x20 | 17)       # ~140 mA limit
        else:
            self.write(REG_PA_DAC, 0x84)
            self.write(REG_PA_CONFIG, 0x80 | (p - 2))
            self.write(REG_OCP, 0x20 | 11)       # ~100 mA limit
        return dict(c)

    # ---- radio operations ------------------------------------------------
    def receive(self):
        """Enter continuous receive."""
        self.mode(MODE_STDBY)
        self.write(REG_DIO_MAPPING1, 0x00)  # DIO0 = RxDone
        self.write(REG_FIFO_ADDR_PTR, 0x00)
        self.write(REG_IRQ_FLAGS, 0xFF)
        self.mode(MODE_RX_CONT)

    def in_rx(self):
        return self.read(REG_OP_MODE) == (MODE_LORA | MODE_RX_CONT)

    def send(self, data, timeout_ms=5000):
        """Transmit up to 255 bytes. Returns True on TxDone. Leaves the
        radio in standby; call receive() afterwards."""
        if not 0 < len(data) <= 255:
            raise ValueError("payload must be 1-255 bytes")
        self.mode(MODE_STDBY)
        self.write(REG_DIO_MAPPING1, 0x40)  # DIO0 = TxDone
        self.write(REG_FIFO_ADDR_PTR, 0x00)
        self._write_fifo(data)
        self.write(REG_PAYLOAD_LENGTH, len(data))
        self.write(REG_IRQ_FLAGS, 0xFF)
        self.mode(MODE_TX)
        start = time.ticks_ms()
        while not self.read(REG_IRQ_FLAGS) & IRQ_TX_DONE:
            if time.ticks_diff(time.ticks_ms(), start) > timeout_ms:
                self.mode(MODE_STDBY)
                return False
            time.sleep_ms(2)
        self.write(REG_IRQ_FLAGS, 0xFF)
        return True

    def poll(self):
        """Return a received packet as a dict, or None if nothing arrived."""
        if self.dio0 is not None and not self.dio0.value():
            return None
        flags = self.read(REG_IRQ_FLAGS)
        if not flags & IRQ_RX_DONE:
            return None
        self.write(REG_IRQ_FLAGS, 0xFF)
        n = self.read(REG_RX_NB_BYTES)
        self.write(REG_FIFO_ADDR_PTR, self.read(REG_FIFO_RX_CURRENT))
        data = self._read_fifo(n) if n else b""
        snr_raw = self.read(REG_PKT_SNR)
        snr = (snr_raw - 256 if snr_raw > 127 else snr_raw) / 4
        prssi = self.read(REG_PKT_RSSI)
        base = -157 if self.cfg["freq"] > 779 else -164
        rssi = base + prssi * 16 / 15 if snr >= 0 else base + prssi + snr
        return {"data": data, "rssi": round(rssi), "snr": snr,
                "crc_ok": not flags & IRQ_CRC_ERR}
