"""关主场的 Z 线圈标定里，用 ±I 配对得到的 K、Hz/V 与零场偏置是多少？

电流读数在不同示波器量程有零点误差，信号源在低电平档的增益也不同；同一 |I| 的正负两点同量程，相减后
零点误差抵消，所以 K 取 Δf/ΔI。零场偏置用驱动电压作横轴求（电压零点误差远小于电流读数），
符号以线圈正电流的场为正。只读运行目录，不依赖正式分析。

用法：python scripts/Coil_Constant_Calibration/paired_coil_constant.py 1219_201542_z14_coil_const [更多运行]
"""
import argparse

import numpy as np
from scipy.optimize import curve_fit

from lab_workflows.common import data_root

EDGE_HWHM = 2.0  # 峰离扫频窗边不足这么多个线宽的曲线不用


def lineshape(frequency, amplitude, gamma, center, background):
    return background + amplitude * gamma / np.hypot(frequency - center, gamma)


def load_points(run_dir):
    """每个目标电流一条：{目标电流: (实测电流 mA, 驱动电压 V, 带符号中心 Hz, 中心误差 Hz)}。"""
    points = {}
    for path in sorted(run_dir.glob("raw/current_*/frequency_scan.npz")):
        data = np.load(path)
        target, current, drive = (float(data[key]) for key in ("target_current_ma", "current_ma", "drive_v"))
        frequency, response = data["frequency_hz"][2:], data["r_mean_v"][2:]  # 头两点受换电流影响
        if not frequency.size:
            continue
        peak = frequency[response.argmax()]
        if min(peak - frequency[0], frequency[-1] - peak) < 400:
            print(f"  {target:+.0f} mA：峰不在窗口内，跳过")
            continue
        best, covariance = curve_fit(lineshape, frequency, response, [np.ptp(response), 200, peak, response.min()])
        if min(best[2] - frequency[0], frequency[-1] - best[2]) < EDGE_HWHM * abs(best[1]):
            print(f"  {target:+.0f} mA：峰太靠窗口边，跳过")
            continue
        points[target] = (current, drive, np.sign(target) * best[2], float(np.sqrt(covariance[2, 2])))
    return points


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_ids", nargs="+")
    constants, offsets = [], []
    for run_id in parser.parse_args().run_ids:
        print(run_id)
        points = load_points(data_root() / "Coil_Constant_Calibration" / run_id)
        for target in sorted(value for value in points if value > 0 and -value in points):
            plus, minus = np.array(points[target]), np.array(points[-target])
            d_current, d_drive, d_center = (plus - minus)[:3]
            hz_per_volt = d_center / d_drive
            offset = (plus[2] + minus[2] - hz_per_volt * (plus[1] + minus[1])) / 2
            constants.append(d_center / d_current)
            offsets.append(offset)
            print(f"  ±{target:3.0f} mA: K = {constants[-1]:.2f} Hz/mA, {hz_per_volt:.1f} Hz/V, "
                  f"I/V = {d_current / d_drive:.3f} mA/V, 零场偏置 {offset:+.1f} Hz")
    print(f"K = {np.mean(constants):.2f} Hz/mA（{len(constants)} 对，标准差 {np.std(constants, ddof=1):.2f}），"
          f"零场偏置 {np.mean(offsets):+.0f} Hz（标准差 {np.std(offsets, ddof=1):.0f}）")


if __name__ == "__main__":
    main()
