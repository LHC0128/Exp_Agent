"""按台账里的线圈几何算各线圈的中心场系数 K 和气室内均匀性，作为实测标定的对照值。

几何读 params/coils.yaml 的 geometry 与匝数。只算自由空间，不含外层磁屏蔽的增强；
圆线圈按平均绕线半径的圆环叠加，余弦绕组按每槽 1 根直导线、两端沿桶壁短弧闭合计算。

用法（离线，不连接仪器）：
    python scripts/Coil_Constant_Calibration/coil_constant_from_geometry.py
"""
from __future__ import annotations

import numpy as np

from lab_workflows.coil_registry import load_coil_registry

MU0 = 4e-7 * np.pi
GAMMA_HZ_PER_NT = 7.0
CELL_HALF_MM = 5.0
ARC_SEGMENTS = 48


def segment_field(points: np.ndarray, start: np.ndarray, end: np.ndarray) -> np.ndarray:
    """直导线 start→end 通 1 A 时在各点的磁场（T）。"""
    direction = (end - start) / np.linalg.norm(end - start)
    to_start, to_end = points - start, points - end
    cross = np.cross(direction, to_start)
    cosines = to_start @ direction / np.linalg.norm(to_start, axis=1) - to_end @ direction / np.linalg.norm(to_end, axis=1)
    return MU0 / (4 * np.pi) * cross / (cross**2).sum(axis=1)[:, None] * cosines[:, None]


def path_field(points: np.ndarray, path: np.ndarray) -> np.ndarray:
    return sum(segment_field(points, a, b) for a, b in zip(path[:-1], path[1:]))


def ring_coil_field(points: np.ndarray, axis: int, geometry: dict, turns: list[int]) -> np.ndarray:
    angles = np.linspace(0, 2 * np.pi, 361)
    radius = geometry["radius_mm"] * 1e-3
    field = np.zeros_like(points)
    for position, count in zip(geometry["positions_mm"], turns, strict=True):
        path = np.zeros((len(angles), 3))
        path[:, (axis + 1) % 3], path[:, (axis + 2) % 3] = radius * np.cos(angles), radius * np.sin(angles)
        path[:, axis] = position * 1e-3
        field += count * path_field(points, path)
    return field


def cosine_coil_field(points: np.ndarray, axis: int, geometry: dict) -> np.ndarray:
    """每根导线与隔着场轴的镜像导线连成一个回路；电流方向使中心场指向 +axis。"""
    radius, half = geometry["radius_mm"] * 1e-3, geometry["half_length_mm"] * 1e-3
    field = np.zeros_like(points)
    for degrees in geometry["wire_angles_deg"]:
        angle = np.radians(degrees)
        sides = [(-angle, angle), (np.pi + angle, np.pi - angle)] if axis == 0 else [
            (angle, np.pi - angle), (-angle, angle - np.pi)]
        for first, second in sides:
            arc = np.linspace(first, second, ARC_SEGMENTS + 1)
            rim = np.column_stack([radius * np.cos(arc), radius * np.sin(arc)])
            near = np.column_stack([rim, np.full(len(arc), -half)])
            far = np.column_stack([rim, np.full(len(arc), half)])[::-1]
            field += path_field(points, np.vstack([near, far, near[:1]]))
    return field


def coil_field(points: np.ndarray, entry: dict) -> np.ndarray:
    axis, geometry = "xyz".index(entry["axis"]), entry["geometry"]
    if entry["shape"] == "cosine":
        return cosine_coil_field(points, axis, geometry)
    return ring_coil_field(points, axis, geometry, geometry.get("turns_at_positions", entry["turns"]))


def main() -> None:
    grid = np.linspace(-CELL_HALF_MM, CELL_HALF_MM, 5) * 1e-3
    cell = np.stack(np.meshgrid(grid, grid, grid, indexing="ij"), axis=-1).reshape(-1, 3)
    print(f"{'线圈':<8}{'µT/A':>10}{'Hz/mA':>10}{'台账设计值':>10}{'气室内最大偏差':>12}")
    for coil_id, entry in load_coil_registry()["coils"].items():
        center = coil_field(np.zeros((1, 3)), entry)[0]
        strength = abs(center["xyz".index(entry["axis"])])
        deviation = np.linalg.norm(coil_field(cell, entry) - center, axis=1).max() / strength
        print(f"{coil_id:<8}{strength * 1e6:>12.2f}{strength * 1e6 * GAMMA_HZ_PER_NT:>10.0f}"
              f"{entry['design_K']['value']:>12}{deviation:>14.3%}")


if __name__ == "__main__":
    main()
