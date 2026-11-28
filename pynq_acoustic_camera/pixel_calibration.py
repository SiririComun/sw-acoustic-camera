"""Optional measured mapping from raw PL pixels to camera pixels."""

import json
import math
from pathlib import Path


class PixelCalibration:
    def __init__(self, path, width, height):
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if data.get('version') != 1:
            raise ValueError('Pixel calibration requires version 1')
        self.width = width
        self.height = height
        self.matrices = {}
        for estimator in ('pdoa', 'tdoa'):
            if estimator not in data:
                continue
            matrix = data[estimator].get('matrix')
            if (not isinstance(matrix, list) or len(matrix) != 2 or
                    any(not isinstance(row, list) or len(row) != 3 for row in matrix) or
                    any(isinstance(value, bool) or not isinstance(value, (int, float)) or
                        not math.isfinite(value) for row in matrix for value in row)):
                raise ValueError('Invalid {} 2x3 pixel matrix'.format(estimator))
            self.matrices[estimator] = matrix
        if not self.matrices:
            raise ValueError('Pixel calibration has no estimator matrix')

    def apply(self, estimator, pixel):
        if pixel is None or estimator not in self.matrices:
            return pixel
        x, y = pixel
        x_row, y_row = self.matrices[estimator]
        mapped_x = int(round(x_row[0] * x + x_row[1] * y + x_row[2]))
        mapped_y = int(round(y_row[0] * x + y_row[1] * y + y_row[2]))
        if not (0 <= mapped_x < self.width and 0 <= mapped_y < self.height):
            return None
        return mapped_x, mapped_y
