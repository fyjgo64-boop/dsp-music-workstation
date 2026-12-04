from binascii import crc_hqx
from dataclasses import replace
from threading import Event
import unittest
from unittest.mock import patch

import numpy as np
from scipy.signal import lfilter

from dsp_workstation import native_cuda
from dsp_workstation.dsp import lowpass
from dsp_workstation.formula import Formula
from dsp_workstation.lab_page import LabSettings, observe
from dsp_workstation.processing import ProcessingRoute
from dsp_workstation.scope import ARB_POINTS, BLOCK, FORMULA_WAVE, Capture, Generator, RATE, ScopeSettings, reference_block
from dsp_workstation.scope_ssh import MATLAB_FIR_BLOCK, MatlabScope
from dsp_workstation.scope_trigger import Sweep, Trigger, TriggerDetector, TriggerKind
from dsp_workstation.scope_uart import CONFIG, FORMULA, REPORT, SETTINGS, TRACE, TraceDecoder, configure_frame, formula_frame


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

    def test_scope_edges_match_exact_phase_across_blocks(self):
        for frequency in (1875, 682.915):
            counts = (BLOCK, BLOCK, 23, 1860, 7)
            exact = (np.arange(sum(counts)) * round(frequency * 1000)) % (RATE * 1000)
            for waveform in (1, 3):
                with self.subTest(frequency=frequency, waveform=waveform):
                    settings = ScopeSettings(waveform=waveform, frequency=frequency)
                    generator = Generator(reference_block)
                    raw = np.concatenate([generator.step(settings, count)[:, 0] for count in counts])
                    ideal = np.where(exact * 2 < RATE * 1000, 1., -1.) if waveform == 1 else (
                        2 * exact / (RATE * 1000) - 1)
                    np.testing.assert_allclose(raw, settings.amplitude * ideal, rtol=0, atol=1e-15)

    def test_cutoff_is_half_power_in_software_and_uart(self):
        def magnitude(alpha, frequency):
            sine = np.sin(np.pi * frequency / RATE)
            return alpha / np.sqrt(alpha**2 + 4 * (1 - alpha) * sine**2)

        for frequency in (1, 1800, 10000, 19000, 24999):
            with self.subTest(frequency=frequency):
                settings = ScopeSettings(cutoff=frequency)
                self.assertAlmostEqual(magnitude(settings.alpha, frequency), 1 / np.sqrt(2), places=12)
                alpha_q15 = SETTINGS.unpack(configure_frame(0, settings)[2:-2])[6]
                self.assertLessEqual(abs(alpha_q15 / 32768 - settings.alpha), .5 / 32768)

    def test_formula_time_and_filter_state_continue_between_blocks(self):
        formula = Formula(r'x[n]=\begin{cases}\frac{n}{1000} & n < 257 \\ -0.2 & \text{otherwise}\end{cases}')
        settings = ScopeSettings(waveform=FORMULA_WAVE, formula=formula)
        generator = Generator(reference_block)
        trace = np.concatenate((generator.step(settings, 177), generator.step(settings, 143)))
        np.testing.assert_allclose(trace, Generator(reference_block).step(settings, 320), atol=1e-13)
        self.assertAlmostEqual(trace[256, 0], .256)
        self.assertAlmostEqual(trace[257, 0], -.2)
        self.assertNotEqual(trace[257, 0], trace[257, 1])
        other = replace(settings, formula=Formula(r'\frac{n}{1000}'))
        self.assertEqual(generator.step(other, 1)[0, 0], 0)

    def test_formula_table_transport_contains_quantized_period_and_offset(self):
        settings = ScopeSettings(waveform=FORMULA_WAVE, formula=Formula(r'A\sin(2\pi f t)'),
                                 frequency=1000, amplitude=.8, offset=.1)
        packet = formula_frame(71, settings)
        self.assertEqual(packet[:3], FORMULA + bytes((71,)))
        self.assertEqual(crc_hqx(packet[2:-2], 0xffff), int.from_bytes(packet[-2:], 'little'))
        data = np.frombuffer(packet[3:-2], '<i2')
        self.assertEqual(len(data), ARB_POINTS)
        np.testing.assert_array_equal(data[::ARB_POINTS // 4], np.rint(np.array([.1, .9, .1, -.7]) * 32767))
        configure = configure_frame(71, settings, commit_formula=True)
        self.assertEqual(SETTINGS.unpack(configure[2:-2])[1], 0x3c)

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


class FirInputChecks(unittest.TestCase):
    def test_cuda_inputs_use_aligned_contiguous_double_buffers(self):
        samples = np.arange(24, dtype=np.float32).reshape(4, 6).T[::2]
        coefficients = np.array([.2, -.3, .4, -.1], dtype='>f4')[::2]
        converted = native_cuda._fir_inputs(samples, coefficients)
        for result, original in zip(converted, (samples, coefficients)):
            self.assertEqual(result.dtype, np.float64)
            self.assertTrue(result.flags.c_contiguous)
            self.assertTrue(result.flags.aligned)
            np.testing.assert_array_equal(result, original)

    def test_cuda_rejects_invalid_arguments_before_loading_dll(self):
        samples = np.ones((5, 2))
        coefficients = np.ones(2)
        invalid = ((samples[:, 0], coefficients, 1),
                   (samples, coefficients[None, :], 1),
                   (samples, [1j], 1),
                   (samples, [np.nan], 1),
                   (samples, coefficients, 0))
        with patch.object(native_cuda, 'library') as library:
            for x, h, repeats in invalid:
                with self.assertRaises(ValueError):
                    native_cuda.fir(x, h, repeats)
            library.assert_not_called()

    def test_matlab_route_rejects_oversized_fir_without_opening_session(self):
        route = ProcessingRoute('matlab-local')
        for taps in (0, 4098, 16385, 16386):
            with self.subTest(taps=taps), self.assertRaisesRegex(ValueError, '1 至 4097'):
                route.fir(np.ones((7, 2)), np.ones(taps))
        with self.assertRaisesRegex(ValueError, '1 至 8'):
            route.fir(np.ones((7, 9)), np.ones(1))
        self.assertIsNone(route._matlab)

    def test_matlab_stream_rejects_invalid_blocks_before_sending(self):
        stream = MatlabScope(None, Event())
        with self.assertRaisesRegex(ValueError, '每块最多'):
            stream.fir(np.ones((MATLAB_FIR_BLOCK + 1, 2)), np.ones(1))
        with self.assertRaisesRegex(ValueError, '有限值'):
            stream.fir(np.ones((7, 2)), [np.inf])


class LabChecks(unittest.TestCase):
    def test_live_window_includes_the_continuous_fir_history(self):
        settings = LabSettings(8000, (), Formula(r'A\sin(2\pi f t)'), 431, .65, 32, 128, 1300, 64, 'hamming')
        full = settings.formula.sample_range(0, 977, rate=settings.rate, frequency=431, amplitude=.65)
        coefficients = lowpass(settings.rate, settings.cutoff, settings.order, settings.window)
        filtered = lfilter(coefficients, [1.0], full)
        for end in (30, 383, 977):
            with self.subTest(end=end):
                (raw, output), _, _, count, long_count = observe(settings, end)
                np.testing.assert_allclose(raw[1], full[end-count:end], atol=1e-14)
                np.testing.assert_allclose(output[1], filtered[end-count:end], atol=1e-14)
                self.assertEqual(raw[0][-1], 0)
                self.assertEqual(long_count, min(end, settings.fft_points))


if __name__ == '__main__':
    unittest.main()
