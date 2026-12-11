"""DG900 易失性任意波下载与播放配置。"""

import logging

from typing import Optional

import numpy as np

from hardware_gate.journal import journaled

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from signal_generator._host import DG900Host
else:
    DG900Host = object  # 宿主协议只用于类型检查，运行时基类不变

logger = logging.getLogger("signal_generator.dg900")


@journaled
class DG900ArbMixin(DG900Host):
    """归一化波表分块下载与任意波输出配置。"""

    @staticmethod
    def _arb_codes(values) -> np.ndarray:
        if np.iscomplexobj(values):
            raise ValueError("任意波数据必须是实数")
        values = np.asarray(values, dtype=np.float64)
        if values.ndim != 1 or not np.isfinite(values).all() or np.any(np.abs(values) > 1):
            raise ValueError("任意波数据必须是一维、有限且位于 [-1, 1]，不会裁剪或重采样")
        return np.rint(values * np.where(values >= 0, 32767, 32768)).astype(np.int16)

    def _arb_chunks(self, codes: np.ndarray) -> list[str]:
        chunks: list[str] = []
        current: list[str] = []
        size = 0
        for code in codes:
            token = str(code)
            added = len(token) + (1 if current else 0)
            if current and size + added > self.MAX_ARB_CHUNK_BYTES:
                chunks.append(",".join(current))
                current = []
                size = 0
                added = len(token)
            current.append(token)
            size += added
        if current:
            chunks.append(",".join(current))
        return chunks

    def send_arbitrary_waveform(self, values,
                                channel: Optional[int] = None) -> None:
        """按 DG900 Pro 手册将归一化波表分块下载到易失存储器。"""
        ch = self._ch(channel)
        codes = self._arb_codes(values)
        if not self.MIN_ARB_POINTS <= len(codes) <= self.MAX_ARB_POINTS:
            raise ValueError(
                f"点数需在 {self.MIN_ARB_POINTS} ~ {self.MAX_ARB_POINTS} 之间，"
                f"实际为 {len(codes)}"
            )
        chunks = self._arb_chunks(codes)
        self.clear_status()
        for index, data in enumerate(chunks):
            if len(chunks) == 1 or index == len(chunks) - 1:
                flag = "END"
            elif index == 0:
                flag = "HEADer"
            else:
                flag = "CONTinue"
            self.write(
                f":SOURce{ch}:TRACe:DATA:DAC16 CODE,{flag},{data}"
            )
        self.wait_for_operation_complete()
        self.raise_for_errors()

    def setup_arbitrary(self, y_values, freq: float = 1000.0,
                        amplitude: float = 5.0, offset: float = 0.0,
                        phase: float = 0.0,
                        channel: Optional[int] = None,
                        output: bool = True) -> None:
        ch = self._ch(channel)
        output_before: bool | None = None
        try:
            output_before = self.get_output(ch)
        except Exception:
            pass
        try:
            if not output:
                self.set_output(False, ch)
            self.send_arbitrary_waveform(y_values, ch)
            self.apply_wave("ARBitrary", channel=ch, freq=freq, amp=amplitude, offset=offset, phase=phase)
            if output:
                self.set_output(True, ch)
        except Exception:
            if output_before is not None:
                try:
                    self.set_output(output_before, ch)
                except Exception:
                    logger.exception("DG900 任意波失败后恢复输出状态失败")
            raise
