from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from dsp_workstation.equalizer import EqState, equalizer_plan
from dsp_workstation.studio_mix import Mixer
from dsp_workstation.studio_model import Clip, MediaPool, Project, Track, load_project, save_project
from dsp_workstation.studio_transport import AudioPacket, InputAlignment


class StudioChecks(unittest.TestCase):
    def test_file_project_preserves_source_trim_route_and_automation(self):
        with TemporaryDirectory() as root:
            pool = MediaPool()
            self.addCleanup(pool.close)
            samples = np.full((128, 2), .25, dtype=np.float32)
            asset = pool.add_samples(samples)
            clip = Clip('片段', 4, 80, asset=asset, offset=3)
            bus = Track('输出总线', 'bus', pan=-1)
            track = Track('输入音频', clips=(clip,), output=bus.id, pan=-1, gain_points=((4, 0), (50, -6)))
            project = Project(tracks=(track, bus))
            saved = Path(root) / 'test.dspproj'
            save_project(saved, project, pool)
            loaded, media = load_project(saved)
            try:
                self.assertEqual(loaded, project)
                mix = Mixer(loaded, media).render(0, 100)
                np.testing.assert_allclose(mix.samples[[0, 4, 50, 84], 0], [0, .25, .25 * 10 ** -.3, 0], atol=1e-7)
                np.testing.assert_array_equal(mix.samples[:, 1], np.zeros(100))
            finally:
                media.close()

    def test_recording_alignment_spans_an_arrangement_loop_seam(self):
        align = InputAlignment()
        packet = AudioPacket(1, 0, 512, ((480, 0, 512, 0),), {}, np.empty((512, 2)), False)
        self.assertEqual(align.spans(packet, 128, 512), ((480, 128, 384, 0),))
        packet = replace(packet, clock=1024, spans=((992, 0, 16, 0), (32, 16, 496, 1)))
        self.assertEqual(align.spans(packet, 128, 512), ((864, 0, 128, 0), (992, 128, 16, 0), (32, 144, 368, 1)))

    def test_equalizer_fir_and_iir_flat_gain_and_fir_block_continuity(self):
        data = np.random.default_rng(2).normal(0, .2, size=(2048, 2)).astype(np.float32)
        for mode in ('iir', 'fir'):
            fil = EqState(equalizer_plan(48000, [0] * 6, mode), data)
            np.testing.assert_allclose(fil.process(0, len(data)), data, atol=2e-6)
        plan = equalizer_plan(48000, [8, 5, 0, -2, -2, 0], 'fir')
        state = EqState(plan, data)
        result = np.concatenate((state.process(0, 801), state.process(801, 1247)))
        np.testing.assert_allclose(result, EqState(plan, data).process(0, len(data)), atol=2e-6)


if __name__ == '__main__':
    unittest.main()
