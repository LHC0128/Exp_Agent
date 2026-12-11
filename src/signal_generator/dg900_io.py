"""DG900 底层 SCPI 与 IEEE 488.2 公用命令。"""

import logging

from hardware_gate.journal import journaled

from typing import TYPE_CHECKING, cast

from pyvisa.resources import MessageBasedResource

if TYPE_CHECKING:
    from signal_generator._host import DG900Host
else:
    DG900Host = object  # 宿主协议只用于类型检查，运行时基类不变

logger = logging.getLogger("signal_generator.dg900")


@journaled
class DG900IOMixin(DG900Host):
    """底层 SCPI 查询与错误队列读取。"""

    # ------------------------------------------------------------------
    # SCPI 底层
    # ------------------------------------------------------------------

    def write(self, command: str) -> None:
        """发送 SCPI 命令."""
        self._ensure_connected()
        logger.debug(">> %s", command)
        cast(MessageBasedResource, self._inst).write(command)  # _ensure_connected 失败即抛异常

    def clear_status(self) -> None:
        """清除上一事务遗留的状态和错误队列."""
        self.write("*CLS")

    def wait_for_operation_complete(self) -> None:
        """等待此前发送的命令全部执行完成."""
        response = self.query("*OPC?").strip()
        if response not in {"1", "+1"}:
            raise RuntimeError(f"DG900 *OPC? 返回异常: {response!r}")

    def raise_for_errors(self, *, max_errors: int = 20) -> None:
        """读取 SCPI 错误队列，发现当前事务错误时立即失败."""
        errors: list[str] = []
        for _ in range(max_errors):
            response = self.query(":SYSTem:ERRor?").strip()
            if response.startswith("0,") or response.startswith("+0,"):
                break
            errors.append(response)
        else:
            errors.append("错误队列在限定次数内未清空")
        if errors:
            raise RuntimeError("DG900 设置失败: " + "; ".join(errors))

    def query(self, command: str) -> str:
        """发送 SCPI 查询并返回响应."""
        self._ensure_connected()
        logger.debug(">> %s", command)
        resp = cast(MessageBasedResource, self._inst).query(command).strip()
        logger.debug("<< %s", resp)
        return resp

    def query_float(self, command: str) -> float:
        """查询浮点值。"""
        return float(self.query(command))

    def query_bool(self, command: str) -> bool:
        """查询布尔值，兼容数值和 ON/OFF 响应。"""
        return self.query(command).strip().upper() in {"1", "ON"}

    @classmethod
    def _expand_value(cls, value: str) -> str:
        normalized = value.strip().strip('"').upper()
        return cls._VALUE_NAMES.get(normalized, value.strip().strip('"'))
