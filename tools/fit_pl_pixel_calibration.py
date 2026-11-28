#!/usr/bin/env python3
"""Fit an optional pixel correction from independently measured 2-D points.

Input CSV columns: estimator,raw_x,raw_y,target_x,target_y. Use separate
files for horizontal and vertical assembly orientations and for each acoustic
mode; a calibration only applies to the geometry in which it was measured.
"""

import argparse
import csv
import json
from pathlib import Path

import numpy as np


def fit(rows):
    if len(rows) < 6:
        raise ValueError('At least six measured points are required')
    raw = np.asarray([[float(row['raw_x']), float(row['raw_y'])] for row in rows])
    target = np.asarray([[float(row['target_x']), float(row['target_y'])] for row in rows])
    if not np.isfinite(raw).all() or not np.isfinite(target).all():
        raise ValueError('Calibration coordinates must be finite')
    if np.ptp(raw, axis=0).min() < 30 or np.ptp(target, axis=0).min() < 30:
        raise ValueError('Calibration points must span both image axes')
    design = np.column_stack((raw, np.ones(len(raw))))
    if np.linalg.matrix_rank(design) != 3:
        raise ValueError('Calibration points are collinear')
    coefficients, _, _, _ = np.linalg.lstsq(design, target, rcond=None)
    errors = np.linalg.norm(design @ coefficients - target, axis=1)
    leave_one_out = []
    for index in range(len(rows)):
        keep = np.arange(len(rows)) != index
        held_out_fit, _, _, _ = np.linalg.lstsq(design[keep], target[keep], rcond=None)
        leave_one_out.append(float(np.linalg.norm(
            design[index] @ held_out_fit - target[index])))
    return {
        'matrix': coefficients.T.tolist(),
        'points': len(rows),
        'fit_median_error_px': float(np.median(errors)),
        'fit_max_error_px': float(np.max(errors)),
        'leave_one_out_median_error_px': float(np.median(leave_one_out)),
        'leave_one_out_max_error_px': float(np.max(leave_one_out)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('measurements', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    with args.measurements.open(newline='', encoding='utf-8') as stream:
        reader = csv.DictReader(stream)
        required = {'estimator', 'raw_x', 'raw_y', 'target_x', 'target_y'}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError('CSV needs columns: ' + ','.join(sorted(required)))
        rows = list(reader)
    result = {'version': 1, 'source_measurements': str(args.measurements)}
    for estimator in ('pdoa', 'tdoa'):
        subset = [row for row in rows if row['estimator'].strip().lower() == estimator]
        if subset:
            result[estimator] = fit(subset)
    if len(result) == 2:
        raise ValueError('CSV contains no pdoa or tdoa rows')
    args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
