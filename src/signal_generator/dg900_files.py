"""DG900 仪器文件管理：目录列表、删除、上传与播放配置。"""

import csv
import math

from typing import Optional

import numpy as np

from hardware_gate.journal import journaled

from typing import TYPE_CHECKING, cast

from pyvisa.resources import MessageBasedResource

if TYPE_CHECKING:
    from signal_generator._host import DG900Host
else:
    DG900Host = object  # 宿主协议只用于类型检查，运行时基类不变


@journaled
class DG900FileMixin(DG900Host):
    """仪器存储器文件操作与 .arb 文件上传。"""

    @staticmethod
    def _file_path(path: str) -> str:
        """统一内部路径，防止别名绕过覆盖检查。"""
        if not isinstance(path, str) or not path.strip():
            raise ValueError("仪器文件路径不能为空")
        path = path.strip().replace("/", "\\")
        if any(ord(char) < 32 or char in '\";' for char in path):
            raise ValueError("仪器文件路径包含无效字符")
        if ":" not in path:
            path = "INT:\\" + path
        drive, relative = path.split(":", 1)
        if drive.upper() not in {"INT", "USB"} or not relative.startswith("\\") or ":" in relative:
            raise ValueError("路径必须位于 INT:\\ 或 USB:\\")
        parts: list[str] = []
        for part in relative.split("\\"):
            if part in {"", "."}:
                continue
            if part == "..":
                if not parts:
                    raise ValueError("路径不能越过存储器根目录")
                parts.pop()
            else:
                parts.append(part)
        normalized = drive.upper() + ":\\" + "\\".join(parts)
        if len(normalized) > 200:
            raise ValueError("仪器文件路径不能超过 200 个字符")
        return normalized

    def list_files(self, path="INT:\\"):
        """返回 name、attribute 和 size_bytes；字节大小不能用于推算点数。"""
        path = self._file_path(path)
        response = self.query(f':MMEMory:CATalog:ALL? "{path}"')
        try:
            fields = next(csv.reader([response], skipinitialspace=True, strict=True))
        except csv.Error as exc:
            raise ValueError(f"目录返回格式无效: {response!r}") from exc
        if len(fields) < 2:
            raise ValueError(f"目录返回格式无效: {response!r}")
        try:
            if min(int(fields[0]), int(fields[1])) < 0:
                raise ValueError
            result = []
            for entry in fields[2:]:
                name, attribute, size = entry.rsplit(",", 2)
                size_bytes = int(size)
                if not name or size_bytes < 0:
                    raise ValueError
                result.append({"name": name, "attribute": attribute, "size_bytes": size_bytes})
        except ValueError as exc:
            raise ValueError(f"目录返回格式无效: {response!r}") from exc
        self.raise_for_errors()
        return result

    def delete_file(self, file_path):
        """删除仪器文件并使本实例对应点数记录失效。"""
        file_path = self._file_path(file_path)
        self._arb_file_points.pop(file_path.casefold(), None)
        self.write(f':MMEMory:DELete "{file_path}"')
        self.wait_for_operation_complete()
        self.raise_for_errors()

    def upload_arb_wave(self, file_path, data, advanced=False, *, overwrite=False):
        """严格上传 .arb 文件，全部确认成功后返回并记录准确点数。"""
        file_path = self._file_path(file_path)
        if not file_path.lower().endswith(".arb"):
            raise ValueError("上传文件名必须以 .arb 结尾")
        codes = self._arb_codes(data)
        count = len(codes)
        if advanced:
            if not self.MIN_ARB_POINTS <= count <= self.MAX_ARB_POINTS:
                raise ValueError(f"高级任意波点数必须在 {self.MIN_ARB_POINTS}～{self.MAX_ARB_POINTS} 之间")
        elif count != self.DEFAULT_ARB_POINTS:
            raise ValueError(f"普通任意波必须恰好 {self.DEFAULT_ARB_POINTS} 点")
        folder, name = file_path.rsplit("\\", 1)
        existing = self.list_files(folder + "\\")
        if not overwrite and any(item["name"].casefold() == name.casefold() for item in existing):
            raise FileExistsError(f"仪器文件已存在: {file_path}；覆盖需显式设置 overwrite=True")
        chunks = self._arb_chunks(codes)
        self._ensure_connected()
        instrument = cast(MessageBasedResource, self._inst)  # _ensure_connected 失败即抛异常
        old_timeout = instrument.timeout
        old_read, old_write = instrument.read_termination, instrument.write_termination
        key = file_path.casefold()
        self._arb_file_points.pop(key, None)
        try:
            instrument.timeout = max(self.timeout, 60_000)
            instrument.read_termination = instrument.write_termination = "\n"
            self.clear_status()
            for index, chunk in enumerate(chunks):
                flag = "END" if index == len(chunks) - 1 else "HEADer" if index == 0 else "CONTinue"
                self.write(f':MMEMory:TRACe:ARB:DATA:DAC "{file_path}",{flag},{chunk}')
                self.wait_for_operation_complete()
                self.raise_for_errors()
        finally:
            instrument.timeout = old_timeout
            instrument.read_termination, instrument.write_termination = old_read, old_write
        self._arb_file_points[key] = count
        return count

    def get_arb_wave_points(self, file_path):
        """仅返回本实例成功上传的点数；未知文件由 config_arb_wave(points=...) 指定。"""
        file_path = self._file_path(file_path)
        try:
            return self._arb_file_points[file_path.casefold()]
        except KeyError as exc:
            raise KeyError(f"没有 {file_path} 的成功上传记录，请显式提供 points") from exc

    def config_arb_wave(self, channel, file_path, freq=None, sample_rate=None,
                        vpp=1.0, offset=0.0, phase=0.0, *, points=None):
        """配置已存文件，16384 点且指定 freq 时用普通模式，其余用高级模式。"""
        if isinstance(channel, bool) or not isinstance(channel, (int, np.integer)) or channel not in (1, 2):
            raise ValueError("DG912 Pro 通道只能是 1 或 2")
        if (freq is None) == (sample_rate is None):
            raise ValueError("freq 和 sample_rate 必须且只能提供一个")
        channel = int(channel)  # 已校验为 1 或 2；numpy 整数转内置 int，SCPI 文本不变
        file_path = self._file_path(file_path)
        if not file_path.lower().endswith((".arb", ".csv")):
            raise ValueError("此接口支持 .arb/.csv，.txt 加载需要未提供的分隔符和数据类型参数")
        points = self.get_arb_wave_points(file_path) if points is None else points
        if isinstance(points, bool) or not isinstance(points, (int, np.integer)) or not self.MIN_ARB_POINTS <= points <= self.MAX_ARB_POINTS:
            raise ValueError(f"points 必须是 {self.MIN_ARB_POINTS}～{self.MAX_ARB_POINTS} 之间的整数")
        if not all(math.isfinite(value) for value in (vpp, offset, phase)) or vpp <= 0:
            raise ValueError("幅度必须为有限正数，偏置和相位必须有限")
        if freq is not None and (not math.isfinite(freq) or freq <= 0):
            raise ValueError("freq 必须为有限正数")
        advanced = sample_rate is not None or points != self.DEFAULT_ARB_POINTS
        if advanced:
            sample_rate = points * cast(float, freq) if sample_rate is None else sample_rate
            if not math.isfinite(sample_rate) or not self.MIN_SAMPLE_RATE <= sample_rate <= self.MAX_SAMPLE_RATE:
                raise ValueError(f"高级采样率需在 {self.MIN_SAMPLE_RATE}～{self.MAX_SAMPLE_RATE} Sa/s，不会自动降频")
        prefix = f":SOURce{channel}"
        self.clear_status()
        self.write(f"{prefix}:FUNCtion:SEQuence:ARB:STATe {int(advanced)}")
        if advanced:
            self.write(f'{prefix}:FUNCtion:SEQuence:ARB:LOAD "{file_path}"')
            self.write(f"{prefix}:FUNCtion:SEQuence:ARB:SRATe {sample_rate}")
        else:
            self.set_shape("CUSTom", channel)
            self.write(f':MMEMory:LOAD:DATA {channel},"{file_path}"')
            self.set_frequency(cast(float, freq), channel)  # 普通模式下 sample_rate 为空，freq 必有值
        self.set_amplitude(vpp, channel)
        self.set_offset(offset, channel)
        self.set_phase_adjust(phase, channel)
        self.wait_for_operation_complete()
        self.raise_for_errors()
