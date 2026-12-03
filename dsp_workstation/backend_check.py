import json
from time import perf_counter

import numpy as np

from .equalizer import EqState, equalizer_plan
from .matlab_local import LocalMatlab, installed_matlab, scripts_directory
from .processing import ProcessingRoute, scipy_fir
from .studio_mix import Mixer
from .studio_model import Clip, MediaPool, Project, Track


def check_backend(key, destination):
    executable = installed_matlab() if key == 'matlab-local' else None
    matlab = LocalMatlab(executable, scripts_directory()) if executable else None
    processing = ProcessingRoute(key, matlab=matlab)
    result = {'backend': key}
    code = 1
    try:
        rate = 48000
        time = np.arange(1536) / rate
        source = np.column_stack((.31 * np.sin(2 * np.pi * 443 * time),
                                  .57 * np.sin(2 * np.pi * 772 * time))).astype(np.float32)
        coefficients = np.array([.17, .24, .37, .22])
        expected = scipy_fir(source.astype(np.float64), coefficients)
        filtered = processing.fir(source, coefficients)
        plan = equalizer_plan(rate, (3, -1, 1, -2, 3, 0), 'fir')
        eq = EqState(plan, source, processing=processing)
        reference_eq = EqState(plan, source)
        actual_eq = eq.process(0, 512)
        predicted_eq = reference_eq.process(0, 512)
        pool = MediaPool()
        try:
            asset = pool.add_samples(source)
            tracks = (Track('Backend check', clips=(Clip('Tone', 0, len(source), asset=asset),)),)
            project = Project('Backend check', tracks=tracks, master_gain=-7)
            master = Mixer(project, pool, processing).render(0, 512).samples
            reference = Mixer(project, pool).render(0, 512).samples
        finally:
            pool.close()
        errors = (np.max(np.abs(filtered - expected)), np.max(np.abs(actual_eq - predicted_eq)),
                  np.max(np.abs(master - reference)))
        for label, error in zip(('fir_error', 'equalizer_error', 'master_error'), errors):
            result[label] = float(error)
        if max(errors) > 3e-6:
            raise RuntimeError('后端处理结果超出验收误差')
        measurements = []
        for _ in range(30):
            start = perf_counter()
            processing.master(source[:512], .37)
            measurements.append((perf_counter() - start) * 1000)
        result['audio_block_p95_ms'] = float(np.percentile(measurements, 95))
        result['audio_block_budget_ms'] = 512 / rate * 1000
        if matlab is not None:
            from .scope import Generator, ScopeSettings, reference_block
            session = processing._matlab
            settings = ScopeSettings(frequency=379, amplitude=.67)
            reference = Generator(reference_block).step(settings)
            streamed = Generator(session.compute, session.filter).step(settings)
            error = float(np.max(np.abs(reference - streamed)))
            if error > 2e-12:
                raise RuntimeError('本机 MATLAB 发生器输出超出验收误差')
            result['scope_error'] = error
            result['matlab_executable'] = str(matlab.executable)
            result['matlab_child_pid'] = session.process.pid
        result['status'] = 'passed'
        code = 0
    except Exception as error:
        result['status'] = 'failed'
        result['error'] = str(error) or type(error).__name__
    finally:
        processing.close(wait=True)
        destination.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return code
