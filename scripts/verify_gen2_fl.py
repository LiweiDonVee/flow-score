"""Verify Flow Score dry takes against the same beat in saved FLPs."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from fractions import Fraction
from functools import partial
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import warnings

import numpy as np
from scipy.io import wavfile
from scipy.signal import butter, correlate, resample_poly, sosfiltfilt


FL_CLI = Path.home() / '.local/bin/flstudio.exe'
FL_INSTALL = Path('C:/Program Files/Image-Line/FL Studio 2026')
DOWNBEAT = 'Reference downbeat'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, data):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write('\n')


@dataclass
class Audio:
    path: Path
    rate: int
    pcm: np.ndarray
    digest: str

    @classmethod
    def read(cls, path):
        with warnings.catch_warnings():
            warnings.filterwarnings('ignore', 'Chunk .* not understood, skipping it.', wavfile.WavFileWarning)
            rate, samples = wavfile.read(path)
        if samples.ndim == 1:
            samples = samples[:, None]
        require(samples.shape[1] in (1, 2) and samples.shape[0] > 0, f'Expected a nonempty mono or stereo WAV: {path}')
        pcm = samples.astype(np.float64)
        if samples.dtype.kind in 'ui':
            half_range = 1 << (samples.dtype.itemsize * 8 - 1)
            if samples.dtype.kind == 'u':
                pcm -= half_range
            pcm /= half_range
        require(np.isfinite(pcm).all() and np.any(pcm), f'Expected a finite, nonsilent WAV: {path}')
        return cls(path, rate, pcm, sha256(path))

    @property
    def seconds(self):
        return Fraction(len(self.pcm), self.rate)

    def describe(self):
        return {'path': str(self.path), 'sha256': self.digest, 'sample_rate': self.rate,
                'channels': self.pcm.shape[1], 'frames': len(self.pcm), 'seconds': float(self.seconds),
                'peak': float(np.abs(self.pcm).max())}


def fl_call(exe, work, *argv, status='verified', timeout=30):
    env = dict(os.environ, TEMP=str(work), TMP=str(work), TMPDIR=str(work),
               UV_CACHE_DIR=str(work / 'uv-cache'), PYTHONDONTWRITEBYTECODE='1')
    command = [str(exe), *map(str, argv), '--view', 'full', '--output-budget', '0']
    response = subprocess.run(command, cwd=work, env=env, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=timeout,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    name = ' '.join(map(str, argv[:2]))
    try:
        result = json.loads(response.stdout)
    except json.JSONDecodeError as error:
        raise ValueError(f'FL CLI {name} did not return JSON (exit {response.returncode}): {response.stderr.strip()[-1200:]}') from error
    if response.returncode != 0 or result['status'] != status:
        data = result.get('data') or {}
        detail = data.get('message') or data.get('process') or result.get('reason_code') or response.stderr.strip()
        raise ValueError(f'FL CLI {name} returned {result["status"]} (exit {response.returncode}): {detail}')
    return result['data']


def clip_request(audio, index, start_tick, seconds_per_tick, gain):
    return {'channel_index': index, 'track': index + 1, 'start_tick': start_tick,
            'length_tick': math.ceil(audio.seconds / seconds_per_tick),
            'source_start_ms': 0, 'source_end_ms': float(audio.seconds * 1000), 'gain': gain}


def read_saved(fl, project, grid, labels, sources, planned):
    saved = fl('project', 'inspect', '--input', project, '--section', 'channels', '--section', 'metadata',
               '--section', 'arrangements', '--section', 'markers')
    playlist = fl('playlist', 'list', '--project', project, '--arrangement', 0)
    bar = fl('playlist', 'list', '--project', project, '--arrangement', 0,
             '--from-bar', grid['downbeat_bar'], '--to-bar', grid['downbeat_bar'] + 1, '--limit', 1)
    metadata = saved['metadata']
    meter = [metadata['numerator'], metadata['denominator']]
    bpm_error = saved['tempo_bpm'] - grid['bpm']
    require(abs(bpm_error) < 1e-9 and meter == grid['meter'] and saved['ppq'] == grid['ppq'],
            'Saved BPM, meter or PPQ disagrees with the plan')
    require(metadata['song_mode'] and metadata['current_arrangement'] == 0, 'Project needs active Playlist Song mode')
    require(sha256(project) == saved['source_sha256'] == playlist['source_sha256'] == bar['source_sha256'],
            'Saved readbacks refer to different FLP bytes')
    require(playlist['bar_mapping'] == bar['bar_mapping'] == 'decoded' and bar['window_ticks'][0] == grid['downbeat_tick'],
            'Reference downbeat does not coincide with a saved FL bar boundary')
    markers = [item for item in saved['markers'] if item['arrangement'] == 0 and item['pattern_number'] is None]
    signatures = [(item['position_tick'], [item['numerator'], item['denominator']])
                  for item in markers if item['kind'] == 'signature']
    require(signatures == [(0, meter)], 'Missing saved time signature at tick zero')
    cues = [item for item in markers if item['kind'] == 'marker' and item['name'] == DOWNBEAT]
    require(len(cues) == 1 and cues[0]['position_tick'] == grid['downbeat_tick'] and cues[0]['seconds'] is not None,
            'Missing reference downbeat marker at the saved bar boundary')
    cue = cues[0]
    seconds_per_tick = 60 / (saved['tempo_bpm'] * saved['ppq'])
    cue_error = cue['seconds'] - grid['zero_tick'] * seconds_per_tick - grid['downbeat_offset_seconds']
    require(abs(cue_error) <= seconds_per_tick / 2 + 1e-9, 'Downbeat offset differs by more than half an FL tick')

    channels = {item['iid']: item for item in saved['channels']}
    active = next(item for item in saved['arrangements'] if item['index'] == 0)
    tracks = {item['track']: item for item in active['tracks']}
    clips = sorted(playlist['clips'], key=lambda item: item['track'])
    require(len(clips) == len(channels) == len(sources), 'Saved project needs exactly the intended audio clips and channels')
    observed = []
    for label, source, request, clip in zip(labels, sources, planned, clips):
        track, channel = tracks[clip['track']], channels[clip['channel_iid']]
        path = Path(channel['sample_path']).resolve(strict=True)
        require(path == source.path and sha256(path) == source.digest, f'{label}: saved sample path or bytes changed')
        require(clip['kind'] == 'audio' and channel['type'] == 4 and not clip['muted'] and track['enabled']
                and channel['mixer_track'] == request['track'] and track['name'] == channel['name'] == label,
                f'{label}: saved clip, track, channel or mixer assignment disagrees with the plan')
        placement_error = {key: clip[key] - request[key] for key in ('start_tick', 'length_tick', 'track')}
        require(all(error == 0 for error in placement_error.values()), f'{label}: saved placement error {placement_error}')
        window = clip['source_window']
        require(window['units'] == 'milliseconds' and window['start'] is not None and window['end'] is not None,
                f'{label}: unresolved saved audio source window')
        exact_frames = [window[key] * source.rate / 1000 for key in ('start', 'end')]
        window_error = [exact_frames[0], exact_frames[1] - len(source.pcm)]
        require(max(map(abs, window_error)) < 0.5, f'{label}: FL source window changes the source frame count')
        require(math.isclose(clip['gain'], request['gain'], abs_tol=1e-7), f'{label}: unexpected saved clip gain')
        observed.append({'name': label, 'source': source.describe(), 'clip': clip,
                         'channel_index': channel['index'], 'mixer_track': channel['mixer_track'],
                         'source_frame_window': list(map(round, exact_frames)), 'source_window_error_frames': window_error,
                         'placement_error': placement_error,
                         'duration_rounding_seconds': clip['length_tick'] * seconds_per_tick - float(source.seconds)})
    return {'sha256': saved['source_sha256'], 'producer_version': saved['producer_version'], 'bpm': saved['tempo_bpm'],
            'bpm_error': bpm_error, 'meter': meter, 'ppq': saved['ppq'], 'signature_tick': 0, 'marker': cue,
            'downbeat_bar_window_ticks': bar['window_ticks'], 'downbeat_offset_error_seconds': cue_error, 'clips': observed}


def fit_sources(actual, placed):
    model = np.column_stack([signal.ravel() for signal in placed])
    coefficients, _, rank, _ = np.linalg.lstsq(model, actual.ravel(), rcond=None)
    require(rank == len(placed), 'Beat and dry source signals are indistinguishable in this PCM comparison')
    residual = actual - (model @ coefficients).reshape(actual.shape)
    return coefficients, residual, float(np.linalg.norm(residual) / np.linalg.norm(actual))


def pcm_readback(render, sources, start_seconds, gain):
    """Find both source signals in the native export after sample-rate conversion."""
    exact_start = start_seconds * render.rate
    start = round(exact_start)
    rendered_channels = render.pcm.shape[1]
    converted, placed = [], []
    for source in sources:
        divisor = math.gcd(source.rate, render.rate)
        signal = resample_poly(source.pcm, render.rate // divisor, source.rate // divisor, axis=0)
        signal = signal[:round(source.seconds * render.rate)]
        if signal.shape[1] == 1 and rendered_channels == 2:
            signal = np.repeat(signal, 2, axis=1)
        require(signal.shape[1] == rendered_channels and start + len(signal) <= len(render.pcm),
                f'Native render cannot contain the full signal for {source.path}')
        placed.append(np.pad(signal, ((start, len(render.pcm) - start - len(signal)), (0, 0))))
        converted.append(signal)

    coefficients, residual, full_band_error = fit_sources(render.pcm, placed)
    error_ratio = full_band_error
    cutoff = None
    if any(source.rate != render.rate for source in sources):
        # Match inside the shared passband, away from the resamplers' transition
        # bands. Zero-phase filtering leaves the correlation's time origin intact.
        cutoff = min(render.rate, *(source.rate for source in sources)) / 4
        sos = butter(6, cutoff, fs=render.rate, output='sos')
        placed = [sosfiltfilt(sos, signal, axis=0) for signal in placed]
        filtered = sosfiltfilt(sos, render.pcm, axis=0)
        coefficients, residual, error_ratio = fit_sources(filtered, placed)
        converted = [signal[start:start + len(reference)] for signal, reference in zip(placed, converted)]
    require(error_ratio < 0.02, f'Native FL PCM differs from the two placed sources (residual ratio {error_ratio:.6f})')

    search = round(render.rate * .012)
    origins = []
    for source, signal, aligned, coefficient in zip(sources, converted, placed, coefficients):
        left = max(start - search, 0)
        region = slice(left, start + len(signal) + search)
        isolated = residual[region] + aligned[region] * coefficient
        correlation = sum(correlate(isolated[:, channel], signal[:, channel], mode='valid', method='fft')
                          for channel in range(rendered_channels))
        found = left + int(np.argmax(correlation))
        require(abs(found - start) <= 2, f'{source.path.name}: native render offset is {found - start} samples')
        require(abs(coefficient / gain - 1) < 0.05, f'{source.path.name}: native render gain is {coefficient:.6f}')
        origins.append({'path': str(source.path), 'expected_start_frame': start, 'observed_start_frame': found,
                        'start_error_frames': found - start,
                        'start_error_seconds': float((found - exact_start) / render.rate), 'fitted_gain': float(coefficient)})
    return {'expected_clip_gain': gain, 'relative_residual_rms': error_ratio, 'origins': origins,
            'comparison_lowpass_hz': cutoff, 'full_band_relative_residual_rms': full_band_error}


def verify_take(args, fl, work, grid, clock, name, beat, take, gain, result):
    project = args.output_dir / f'flow-gen2-{name}.flp'
    labels = ['Shared beat', f'Dry {name}']
    sources = [beat, take]
    clips = [clip_request(source, index, grid['zero_tick'], clock, gain) for index, source in enumerate(sources)]
    channels = [{'name': label, 'sample_path': str(source.path), 'kind': 'audio', 'mixer_track': index + 1}
                for index, (label, source) in enumerate(zip(labels, sources))]
    build = {'tempo_bpm': grid['bpm'], 'channels': channels, 'playlist': clips}
    signature = dict(kind='signature', position_tick=0, numerator=grid['meter'][0], denominator=grid['meter'][1])
    mark = {'position_tick': grid['downbeat_tick'], 'name': DOWNBEAT}
    edit = {'metadata': {'numerator': signature['numerator'], 'denominator': signature['denominator']},
            'arrangements': [{'index': 0, 'tracks': [{'track': i + 1, 'name': label} for i, label in enumerate(labels)]}],
            'markers': [{'arrangement': 0, 'markers': [signature, mark]}]}
    base = work / f'{name}-base.flp'
    build_file, edit_file = work / f'{name}-build.json', work / f'{name}-edit.json'
    write_json(build_file, build)
    write_json(edit_file, edit)
    result['requests'] = {'build': build, 'edit': edit}
    fl('project', 'build', '--request', build_file, '--output', base, '--template', args.template, status='artifact_ready')
    fl('project', 'edit', '--input', base, '--request', edit_file, '--output', project, status='artifact_ready')
    result['project'] = str(project)
    result['saved'] = read_saved(fl, project, grid, labels, sources, clips)
    if args.saved_only:
        result['status'] = 'saved_verified'
        return

    wav = project.with_suffix('.wav')
    native_receipt = project.with_suffix('.native.json')
    try:
        engine = fl('render', 'wav', '--project', project, '--output', wav, '--receipt', native_receipt,
                    '--fl-install', args.fl_install, '--timeout', args.render_timeout, timeout=args.render_timeout + 15)
    finally:
        if native_receipt.is_file():
            result['native_receipt'] = str(native_receipt)
    require(engine['backend'] == 'fl_native_batch' and engine['input_sha256'] == result['saved']['sha256']
            and engine['input_unchanged'], 'Native render does not bind to the verified saved FLP')
    expected = [(source.path, source.digest) for source in sources]
    dependencies = [(Path(item['path']).resolve(), item['sha256']) for item in engine['known_sample_dependencies']]
    require(sorted(dependencies) == sorted(expected), 'Native export did not resolve both original source WAVs')
    render = Audio.read(wav)
    require(render.digest == engine['audio']['sha256'], 'Native WAV bytes differ from the render receipt')
    result['render'] = {'backend': engine['backend'], 'process': engine['process'], 'audio': engine['audio'],
                        'path': str(wav), 'expected_minimum_seconds': engine['expected_minimum_seconds']}
    result['render']['pcm_comparison'] = pcm_readback(render, sources, clock * grid['zero_tick'], gain)
    result['status'] = 'verified'


def verify(args):
    require(math.isfinite(args.bpm) and 10 <= args.bpm <= 999 and round(args.bpm, 3) == args.bpm,
            'BPM must be 10–999 with at most three decimal places')
    require(1 <= args.render_timeout <= 1800, 'Render timeout must be 1–1800 seconds')
    numerator, denominator = map(int, args.meter.split('/'))
    require(1 <= numerator <= 255 and denominator in (1, 2, 4, 8, 16, 32, 64, 128), 'Expected meter such as 4/4 or 6/8')
    offset = Fraction(args.downbeat_offset_seconds)
    beat = Audio.read(args.beat.resolve(strict=True))
    require(0 <= offset < beat.seconds, 'Downbeat offset must lie within the beat WAV')
    takes = {}
    for item in args.take:
        name, sep, path = item.partition('=')
        require(sep and path and re.fullmatch('[A-Za-z][A-Za-z0-9_-]{0,39}', name) and name.lower() not in takes,
                f'Expected each take as a unique NAME=PATH: {item}')
        takes[name.lower()] = Audio.read(Path(path).resolve(strict=True))
    gain = min(1.0, 0.92 / (beat.describe()['peak'] + max(take.describe()['peak'] for take in takes.values())))

    args.cli, args.fl_install = args.cli.resolve(strict=True), args.fl_install.resolve(strict=True)
    args.template = (args.fl_install / 'Data/Templates/Minimal/Basic/Basic.flp').resolve(strict=True)
    args.output_dir = args.output_dir.resolve()
    args.output_dir.mkdir()
    report = {'schema_version': 1, 'status': 'failed', 'cli': str(args.cli), 'template': str(args.template), 'takes': {}}
    try:
        with tempfile.TemporaryDirectory(prefix='fl-work-', dir=args.output_dir) as directory:
            work = Path(directory)
            fl = partial(fl_call, args.cli, work)
            report['cli_version'] = fl('--version')['version']
            ppq = fl('project', 'inspect', '--input', args.template, '--section', 'metadata')['ppq']
            require(ppq > 0 and ppq * 4 % denominator == 0, 'Installed template cannot express this meter in whole ticks')
            clock = 60 / (ppq * Fraction(str(args.bpm)))
            ticks_per_bar = numerator * ppq * 4 // denominator
            offset_ticks = round(offset / clock)
            zero_tick = (-offset_ticks) % ticks_per_bar if args.zero_tick is None else args.zero_tick
            downbeat_tick = zero_tick + offset_ticks
            require(zero_tick >= 0 and downbeat_tick % ticks_per_bar == 0,
                    f'Choose a nonnegative --zero-tick that places the downbeat on a {ticks_per_bar}-tick bar')
            grid = {'bpm': args.bpm, 'meter': [numerator, denominator], 'ppq': ppq, 'ticks_per_bar': ticks_per_bar,
                    'zero_tick': zero_tick, 'downbeat_offset_seconds': float(offset), 'downbeat_offset_ticks': offset_ticks,
                    'downbeat_source_frame': round(offset * beat.rate), 'downbeat_tick': downbeat_tick,
                    'downbeat_bar': 1 + downbeat_tick // ticks_per_bar}
            report['grid'] = grid
            for name, take in takes.items():
                result = report['takes'][name] = {'status': 'failed'}
                try:
                    verify_take(args, fl, work, grid, clock, name, beat, take, gain, result)
                except (ValueError, OSError, subprocess.TimeoutExpired) as error:
                    result['error'] = str(error)
            status = 'saved_verified' if args.saved_only else 'verified'
            if all(item['status'] == status for item in report['takes'].values()):
                report['status'] = status
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        report['error'] = str(error)
    receipt = args.output_dir / 'fl-timeline-receipt.json'
    write_json(receipt, report)
    print(json.dumps({'status': report['status'], 'receipt': str(receipt), 'error': report.get('error'),
                      'takes': {name: {key: value for key, value in item.items() if key in ('status', 'error')}
                                for name, item in report['takes'].items()}}, ensure_ascii=False))
    return 1 if report['status'] == 'failed' else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--beat', type=Path, required=True)
    parser.add_argument('--take', action='append', metavar='NAME=PATH', required=True, help='Repeat for each aligned dry WAV')
    parser.add_argument('--output-dir', type=Path, required=True, help='Create a new directory under an existing parent')
    parser.add_argument('--bpm', type=float, required=True)
    parser.add_argument('--meter', default='4/4')
    parser.add_argument('--zero-tick', type=int, help='FL tick corresponding to sample zero of both inputs. Default aligns the first possible bar.')
    parser.add_argument('--downbeat-offset-seconds', default='0', help='Known downbeat time within the beat WAV')
    parser.add_argument('--cli', type=Path, default=FL_CLI)
    parser.add_argument('--fl-install', type=Path, default=FL_INSTALL)
    parser.add_argument('--render-timeout', type=int, default=45)
    parser.add_argument('--saved-only', action='store_true', help='Skip native FL export and PCM comparison')
    args = parser.parse_args()
    try:
        return verify(args)
    except (ValueError, OSError, ZeroDivisionError) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    raise SystemExit(main())
