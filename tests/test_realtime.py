from binascii import crc_hqx
from dataclasses import replace
import unittest

import numpy as np

from dsp_workstation.formula import Formula
from dsp_workstation.scope import Capture, Generator, RATE, ScopeSettings, reference_block
from dsp_workstation.scope_trigger import Sweep, Trigger, TriggerDetector, TriggerKind
from dsp_workstation.scope_uart import CONFIG, REPORT, SETTINGS, TRACE, TraceDecoder, configure_frame


class FormulaChecks(unittest.TestCase):
    def test_latex_functions_powers_and_implicit_multiplication(self):
        time = np.arange(12) / 48000
        formula = Formula(r'\[x(t)=\frac{A}{2}\sin^{2}\left(2\pi ft\right)+\sqrt{0.04}\]')
        signal = formula.samples(time, rate=48000, frequency=400, amplitude=0.8)
        expected = .4 * np.sin(2 * np.pi * 400 * time) ** 2 + .2
        np.testing.assert_allclose(signal, expected)

    def test_cases_and_invalid_expressions(self):
        time = np.arange(5, dtype=float) / 4
        formula = Formula(r'\begin{cases}2t & 0 \le t < 0.5 \\ 0.2 & \text{otherwise}\end{cases}')
        np.testing.assert_allclose(formula.samples(time, rate=4, frequency=1, amplitude=1), [0, .5, .2, .2, .2])
        with self.assertRaises(ValueError):
            Formula(r'\input{file.tex}')
        with self.assertRaises(ValueError):
            Formula(r'\sqrt{-1}').samples(time, rate=4, frequency=1, amplitude=1)


class ScopeChecks(unittest.TestCase):
    def test_generator_continuity_across_different_block_sizes(self):
        settings = ScopeSettings(waveform=2, frequency=682.915, cutoff=1300)
        blocks = Generator(reference_block)
        combined = np.concatenate((blocks.step(settings, 123), blocks.step(settings, 289)))
        np.testing.assert_allclose(combined, Generator(reference_block).step(settings, 412), atol=1e-13)

    def test_schmitt_trigger_ignores_noise_and_pulse_crosses_blocks(self):
        edge = TriggerDetector(Trigger(hysteresis=.10), RATE)
        self.assertEqual(list(edge.events(np.array([-.4, -.01, .01, .04, .18]), 0)), [4])
        pulse = Trigger(Sweep.NORMAL, TriggerKind.POSITIVE_WIDTH, pulse_min_ms=.06, pulse_max_ms=.08)
        detector = TriggerDetector(pulse, RATE)
        self.assertFalse(len(detector.events(np.array([-.8, -.8, .8, .8]), 0)))
        self.assertEqual(list(detector.events(np.array([.8, -.8, -.8]), 4)), [5])

    def test_window_exit_and_runt_discriminate_peak(self):
        trigger = Trigger(kind=TriggerKind.EXIT_WINDOW, level=-.3, upper=.3)
        detector = TriggerDetector(trigger, RATE)
        self.assertEqual(list(detector.events(np.array([-.8, 0, .8, 0, -.8]), 0)), [2, 4])
        runt = Trigger(kind=TriggerKind.RUNT, pulse_min_ms=.02, pulse_max_ms=2, upper=.75)
        detector = TriggerDetector(runt, RATE)
        self.assertEqual(list(detector.events(np.array([-.8, .4, .4, -.8, .45, .8, .4, -.8]), 0)), [3])

    def test_pretrigger_single_and_rearm(self):
        capture = Capture(columns=8)
        trigger = Trigger(sweep=Sweep.SINGLE, pretrigger=50)
        settings = ScopeSettings(stride=1, trigger=trigger)
        signal = np.column_stack(([-1] * 7 + [1] * 5, range(12)))
        self.assertIsNone(capture.process(signal[:7], settings))
        record, index = capture.process(signal[7:], settings)
        self.assertEqual(index, 4)
        self.assertEqual(list(record[:, 1]), list(range(3, 11)))
        self.assertTrue(capture.single_done)
        self.assertIsNone(capture.process(signal, settings))
        self.assertIsNotNone(capture.process(signal, replace(settings, trigger=replace(trigger, arm=1))))

    def test_normal_holds_without_event_and_auto_fills(self):
        signal = np.zeros((1024, 2))
        capture = Capture()
        normal = ScopeSettings(trigger=Trigger(sweep=Sweep.NORMAL))
        self.assertTrue(all(capture.process(signal, normal) is None for _ in range(10)))
        auto = replace(normal, trigger=Trigger(sweep=Sweep.AUTO))
        records = [capture.process(signal, auto) for _ in range(8)]
        frames = [result for result in records if result is not None]
        self.assertEqual(len(frames), 1)
        self.assertIsNone(frames[0][1])

    def test_uart_crc_trigger_fields_and_split_frames(self):
        config = Trigger(sweep=Sweep.SINGLE, kind=TriggerKind.NEGATIVE_WIDTH, source=1,
                         pretrigger=50, arm=99)
        packet = configure_frame(17, ScopeSettings(trigger=config))
        self.assertEqual(packet[:2], CONFIG)
        self.assertEqual(int.from_bytes(packet[-2:], 'little'), crc_hqx(packet[2:-2], 0xffff))
        fields = SETTINGS.unpack(packet[2:-2])
        self.assertEqual(fields[-3:], (256, 54, 99))
        trace = REPORT.pack(17, 15, 423, 2, 256) + np.arange(256, dtype='<i2').tobytes()
        record = TRACE + trace + crc_hqx(trace, 0xffff).to_bytes(2, 'little')
        decoder = TraceDecoder()
        self.assertEqual(list(decoder.feed(b'garbage' + record[:111])), [])
        decoded, = decoder.feed(record[111:])
        self.assertEqual(decoded[:5], (17, 15, 423, 2, 256))
        np.testing.assert_array_equal(decoded[-1].ravel(), np.arange(256))


if __name__ == '__main__':
    unittest.main()
