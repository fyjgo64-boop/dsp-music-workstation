from base64 import b64decode
from binascii import crc_hqx
from io import BytesIO
from pathlib import PureWindowsPath
from unittest import TestCase, skipUnless

import numpy as np
from scipy.io import loadmat, savemat
from scipy.signal import find_peaks

from dsp_workstation.audio import AudioPlayer
from dsp_workstation.backends import Case, matlab_request, matlab_result, native_status, run_benchmark
from dsp_workstation.dsp import close_tone_record, complementary_filters, prepare_program, spectrum
from dsp_workstation.matlab_ssh import MatlabEndpoint
from dsp_workstation.uart import BoardLink, Profile, SimulatedBoard, StatusDecoder, make_command


class FirChecks(TestCase):
    def setUp(self):
        self.case = Case(np.array([[1, 0], [2, 1], [3, 0], [4, -1]]),
                         [0.25, 0.5, 0.25], 48000)

    def test_complementary_filters_and_playback(self):
        bands = complementary_filters(48000, 250, 4000, 128, "hamming")
        impulse = np.zeros(129)
        impulse[64] = 1
        np.testing.assert_allclose(sum(bands), impulse, atol=1e-15)
        audio = np.random.default_rng(0).uniform(-0.2, 0.2, (527, 2)).astype(np.float32)
        program = prepare_program(audio, 48000, 250, 4000, 128)
        np.testing.assert_allclose(sum(program.bands), audio, atol=1e-7)
        player = AudioPlayer(program)
        out = np.empty((600, 2), dtype=np.float32)
        player.render(out)
        np.testing.assert_allclose(out[:len(audio)], audio, atol=1e-7)
        np.testing.assert_array_equal(out[len(audio):], 0)
        monitored = player.monitor.snapshot()
        np.testing.assert_array_equal(monitored[:, :2], audio)
        np.testing.assert_array_equal(monitored[:, 2:], out[:len(audio)])

    def test_zero_padding_and_longer_observation(self):
        fs = 8_000
        _, short = close_tone_record(fs, 128)
        _, long = close_tone_record(fs, 1024)

        def peaks(record):
            frequency, level = spectrum(record, fs, 1024)
            found, _ = find_peaks(level, prominence=2)
            return sum(980 <= frequency[index] <= 1050 for index in found)

        self.assertEqual(peaks(short), 1)
        self.assertEqual(peaks(long), 2)

    @skipUnless(native_status(), "Build the native extension first")
    def test_native_one_frame_and_stereo(self):
        cases = (self.case, Case([[1.0, -2.0]], [0.25, 0.5, 0.25], 48000))
        for case in cases:
            with self.subTest(shape=case.x.shape):
                native = run_benchmark(case, "cpp", repeats=2)
                np.testing.assert_array_equal(native.y, case.reference)
                self.assertEqual(len(native.compute_ms), 2)

    def test_mat_protocol_roundtrip_guard(self):
        request = loadmat(BytesIO(matlab_request(self.case, 3)))
        np.testing.assert_array_equal(request["x"], self.case.x)
        self.assertEqual(request["repeats"].item(), 3)
        self.assertEqual(request["case_id"].item(), self.case.identifier)

        def response(case_id, times):
            target = BytesIO()
            savemat(target, {"case_id": case_id, "protocol_version": 1, "y": self.case.reference,
                             "status": "ok", "compute_ms": times, "device": "MATLAB"})
            return target.getvalue()

        ok = matlab_result(response(self.case.identifier, [1.2, 1.0, 1.1]), self.case,
                           expected_repeats=3)
        self.assertAlmostEqual(ok.median_ms, 1.1)
        with self.assertRaisesRegex(ValueError, "不匹配"):
            matlab_result(response("different", [1.0]), self.case)
        with self.assertRaisesRegex(ValueError, "3 个"):
            matlab_result(response(self.case.identifier, [1.0]), self.case, expected_repeats=3)


class BoardChecks(TestCase):
    def test_checksum_and_frame_reassembly(self):
        self.assertEqual(crc_hqx(b"123456789", 0xFFFF), 0x29B1)
        frame = make_command(4, 7, b"\xFF\x01")
        self.assertEqual(frame[:6], b"\xA8\xC3\x04\x07\xFF\x01")
        self.assertEqual(len(frame), 14)
        board = SimulatedBoard()
        board.write(frame)
        valid = board.read(128)
        bad = bytearray(valid)
        bad[-1] ^= 1
        decoder = StatusDecoder()
        self.assertEqual(decoder.feed(b"\x00\x10" + bad + valid[:1]), [])
        got = decoder.feed(valid[1:])
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].acknowledgment, 7)
        self.assertTrue(got[0].profile.rectangular)

    def test_simulator_applies_both_acknowledged_commands(self):
        board = BoardLink(None)
        try:
            profile = Profile(False, True, True, 4, True)
            status = board.configure(profile)
            self.assertEqual(status.acknowledgment, 2)
            self.assertEqual(status.profile, profile)
        finally:
            board.close()


class SshChecks(TestCase):
    def test_encoded_powershell_command_and_sftp_location(self):
        with self.assertRaises(ValueError):
            MatlabEndpoint("-oProxyCommand=anything", r"D:\Path")
        remote = MatlabEndpoint("matlab-pc", r"D:\Lab Space\DSP O'Brien")
        directory = PureWindowsPath(remote.project_dir)
        input_path = directory / ".dsp-jobs" / "input.mat"
        output_path = directory / ".dsp-jobs" / "output.mat"
        command = remote._matlab_command(directory, input_path, output_path, directory / "log")
        command_line = remote._ssh(remote._options(), command)
        encoded = command_line[-1].rsplit(" ", 1)[1]
        self.assertEqual(b64decode(encoded).decode("utf-16le"), command)
        self.assertIn("StrictHostKeyChecking=yes", command_line)
        self.assertIn("O''''Brien", command)
        self.assertEqual(remote._remote_file(input_path),
                         "matlab-pc:/D:/Lab Space/DSP O'Brien/.dsp-jobs/input.mat")
