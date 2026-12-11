"""DG4000 底层 I/O 与 IEEE 488.2 公用命令。"""

import logging

from hardware_gate.journal import journaled

from typing import TYPE_CHECKING, cast

from pyvisa.resources import MessageBasedResource

if TYPE_CHECKING:
    from signal_generator._host import DG4000Host
else:
    DG4000Host = object  # 宿主协议只用于类型检查，运行时基类不变

logger = logging.getLogger("signal_generator.dg4000")


@journaled
class DG4000IOMixin(DG4000Host):
    """底层 I/O 与 IEEE 488.2 公用命令。"""

    # ==================================================================
    # 底层 I/O
    # ==================================================================

    def _ensure_connected(self) -> None:
        """若未连接则自动连接."""
        if self._inst is None:
            self.connect()

    def write(self, command: str) -> None:
        self._ensure_connected()
        logger.debug(">> %s", command)
        cast(MessageBasedResource, self._inst).write(command)  # _ensure_connected 失败即抛异常

    def query(self, command: str) -> str:
        self._ensure_connected()
        logger.debug(">> %s", command)
        resp = cast(MessageBasedResource, self._inst).query(command).strip()
        logger.debug("<< %s", resp)
        return resp

    def query_float(self, command: str) -> float:
        return float(self.query(command))

    def query_int(self, command: str) -> int:
        return int(float(self.query(command)))

    @staticmethod
    def _expand_scpi_value(value: str) -> str:
        names = {
            "INT": "INTernal", "EXT": "EXTernal", "MAN": "MANual",
            "TRIG": "TRIGgered", "GAT": "GATed", "INF": "INFinity",
            "POS": "POSitive", "NEG": "NEGative",
            "NORM": "NORMal", "INV": "INVerted",
            "SIN": "SINusoid", "SQU": "SQUare", "TRI": "TRIangle",
            "RAMP": "RAMP", "NRAM": "NRAMp", "NOIS": "NOISe",
            "ARB": "ARBitrary", "FSK": "FSKey",
        }
        normalized = value.strip().strip('"').upper()
        return names.get(normalized, value.strip().strip('"'))

    # ==================================================================
    # IEEE 488.2 公用命令
    # ==================================================================

    def idn(self) -> str:
        """查询仪器 ID 字符串."""
        return self.query("*IDN?")

    def reset(self) -> None:
        """复位至出厂默认状态."""
        self.write("*RST")

    def save_state(self, slot: int) -> None:
        """保存当前仪器状态到存储位置 (0-9)."""
        self.write(f"*SAV {slot}")

    def recall_state(self, slot: int) -> None:
        """从存储位置恢复仪器状态 (0-9)."""
        self.write(f"*RCL {slot}")
