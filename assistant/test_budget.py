"""Exercise resource policy and standalone decoder behavior without network access."""

import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import host_budget
import voice


class Limits(TestCase):
    def test_host_vs_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            mem = d / "meminfo"
            mem.write_text("MemAvailable:     512000 kB\n")
            self.assertEqual(host_budget.available_mib(mem, d), 500)
            (d / "memory.max").write_text(str(384 << 20))
            (d / "memory.current").write_text(str(312 << 20))
            (d / "memory.stat").write_text(f"inactive_file {53 << 20}\n")
            self.assertEqual(host_budget.available_mib(mem, d), 125)
            (d / "memory.max").write_text("max")
            self.assertEqual(host_budget.available_mib(mem, d), 500)
            mem.write_text("MemTotal: 512000 kB\n")
            with self.assertRaises(RuntimeError):
                host_budget.available_mib(mem, d)

    def test_no_admission_or_audio_overlay_when_low(self):
        with (
            patch.object(voice.app, "ARM_LINUX", True),
            patch("host_budget.available_mib", return_value=188),
            patch.object(voice.app, "probe") as probe,
        ):
            with self.assertRaisesRegex(RuntimeError, "内存|MiB"):
                voice.run(voice.SpeechOptions("deepseek", "stella"))
            probe.assert_not_called()

    def test_pressure_after_two_low_ticks_or_one_critical(self):
        probe = host_budget.Pressure(
            Mock(side_effect=[73, 300, 94, 70]), Mock(side_effect=[1, 1.5, 2, 3, 4])
        )
        for _ in range(4):
            probe.check()
        with self.assertRaises(RuntimeError):
            probe.check()
        with self.assertRaises(RuntimeError):
            host_budget.Pressure(lambda: 21).check()

    def test_normal_host(self):
        with patch("host_budget.available_mib", return_value=host_budget.START_MIB):
            self.assertEqual(host_budget.admit(), host_budget.START_MIB)
