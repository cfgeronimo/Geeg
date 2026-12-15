import unittest

import provision as p


class ParserTest(unittest.TestCase):
    def test_devices(self):
        t = "List of devices attached\nabc  device product:x model:Y\nzzz offline\nde55e241 device\n\n"
        self.assertEqual(p.parse_devices(t), ["abc", "de55e241"])

    def test_meminfo_and_ram_class(self):
        m = p.parse_meminfo("MemTotal:        3555824 kB\nMemAvailable:   1200000 kB\n")
        self.assertEqual(m["MemTotal"], 3555824)
        self.assertEqual(p.ram_class_gb(3555824), 4)
        self.assertEqual(p.ram_class_gb(5848868), 6)
        self.assertEqual(p.ram_class_gb(5596604), 6)
        self.assertEqual(p.ram_class_gb(7901016), 8)

    def test_df(self):
        t = "Filesystem     1K-blocks    Used Available Use% Mounted on\n/dev/block/dm-5 52000000 20000000 32000000  39% /data\n"
        d = p.parse_df(t)
        self.assertEqual((d["avail_kb"], d["mount"]), (32000000, "/data"))
        self.assertEqual(p.parse_df(""), {})

    def test_battery(self):
        t = "Current Battery Service state:\n  AC powered: false\n  USB powered: true\n  level: 87\n  temperature: 312\n  status: 2\n"
        b = p.parse_battery(t)
        self.assertEqual((b["level"], b["usb_powered"], b["temperature_c"]), (87, True, 31.2))

    def test_thermal(self):
        t = "cpu0-silver=41200\nbattery=31\nbogus=\nxo=-9999999\ntsens_tz_sensor9=687\n"
        self.assertEqual(p.parse_thermal(t), {"cpu0-silver": 41.2, "battery": 31.0, "tsens_tz_sensor9": 68.7})

    def test_wifi_ip(self):
        self.assertEqual(p.parse_wifi_ip("    inet 192.168.1.42/24 brd 192.168.1.255 scope global wlan0"), "192.168.1.42")
        self.assertIsNone(p.parse_wifi_ip(""))

    def test_fast_cores(self):
        sd835 = {i: 1900800 for i in range(4)} | {i: 2457600 for i in range(4, 8)}
        self.assertEqual(p.fast_cores(p.parse_cpu_freqs("\n".join(f"cpu{c}={f}" for c, f in sd835.items()))), [4, 5, 6, 7])
        sd855 = {0: 1785600, 1: 1785600, 2: 1785600, 3: 1785600, 4: 2419200, 5: 2419200, 6: 2419200, 7: 2841600}
        self.assertEqual(p.fast_cores(sd855), [4, 5, 6, 7])
        self.assertEqual(p.fast_cores({}), [])

    def test_assign_ids_orders_twins_by_serial_and_skips_n30(self):
        G = 1024 * 1024
        devs = [
            {"serial": "e06", "model": "ONEPLUS A5010", "mem_kb": int(7.5 * G)},
            {"serial": "c38", "model": "ONEPLUS A5010", "mem_kb": int(5.6 * G)},
            {"serial": "4aa", "model": "ONEPLUS A5010", "mem_kb": int(5.6 * G)},
            {"serial": "b8b", "model": "ONEPLUS A5000", "mem_kb": int(5.6 * G)},
            {"serial": "ZY2", "model": "moto g 5G - 2024", "mem_kb": int(3.4 * G)},
            {"serial": "ZD2", "model": "moto g 5G - 2024", "mem_kb": int(3.4 * G)},
            {"serial": "9B0", "model": "Pixel 4", "mem_kb": int(5.3 * G)},
            {"serial": "081", "model": "Pixel 4a", "mem_kb": int(5.5 * G)},
            {"serial": "de55e241", "model": "CPH2513", "mem_kb": 8 * G},
        ]
        ids = {k: v["serial"] for k, v in p.assign_ids(devs).items()}
        self.assertEqual(ids, {"P1": "e06", "P2": "4aa", "P3": "c38", "P4": "b8b",
                               "P5": "ZD2", "P6": "ZY2", "P7": "9B0", "P8": "081"})
        with self.assertRaises(LookupError):
            p.assign_ids(devs[1:])

    def test_adb_refuses_n30(self):
        with self.assertRaises(PermissionError):
            p.adb("de55e241", "shell", "id")


if __name__ == "__main__":
    unittest.main()
